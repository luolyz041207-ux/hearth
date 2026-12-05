import fs from 'node:fs';
import path from 'node:path';
import {createDoubaoBridge, safeError} from '../vendor/doubao_cdp/bridge.js';

async function stdinJson() {
  let data = '';
  for await (const chunk of process.stdin) data += chunk;
  return JSON.parse(data || '{}');
}

function out(value) {
  process.stdout.write(JSON.stringify(value, null, 0) + '\n');
}

function readJson(file) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); } catch { return {}; }
}

function writeJson(file, value) {
  if (!file) return;
  fs.mkdirSync(path.dirname(file), {recursive: true});
  const tmp = file + '.tmp-' + process.pid;
  fs.writeFileSync(tmp, JSON.stringify(value, null, 2), 'utf8');
  fs.renameSync(tmp, file);
}

function mergeJournal(file, patch) {
  const old = readJson(file);
  writeJson(file, {...old, ...patch, updated_ms: Date.now()});
}

function chatModel(models, wanted) {
  const found = (models || []).find(m => String(m.id) === String(wanted));
  if (!found) return null;
  if (String(found.modeId) === '1' && Number(found.agentMode) === 2 && ['0', '3'].includes(String(found.id))) return found;
  return null;
}

function journalBase(input, state, detail, extra = {}) {
  return {
    ok: false,
    code: 'delivery-unconfirmed',
    owner_id: input.owner_id,
    detail,
    state,
    delivery_in_progress: state !== 'completed' && state !== 'not-sent',
    started_ms: input.started_ms,
    request_marker: input.request_marker,
    ...extra,
  };
}

async function status(input) {
  const bridge = createDoubaoBridge({endpoint: input.endpoint, timeoutMs: 10000, maxConcurrent: 1});
  try {
    const info = await bridge.inspect({refresh: true});
    const wanted = input.model || '0';
    const model = chatModel(info.models, wanted);
    out({ok: true, code: model ? 'ready' : 'model-unavailable', logged_in: true,
      endpoint: input.endpoint, model_available: !!model,
      model: model ? {id: model.id, name: model.name, mode_id: model.modeId} : null,
      account_key: info.accountKey || null,
      models: (info.models || []).map(m => ({id: String(m.id), name: String(m.name), mode_id: String(m.modeId), agent_mode: m.agentMode}))});
  } catch (error) {
    out({ok: false, code: 'unavailable', detail: safeError(error)});
  } finally {
    await bridge.dispose();
  }
}

async function deliver(input) {
  const journal = input.journal_path;
  const stopMarker = input.stop_marker;
  const timeoutSec = Math.max(20, Math.min(170, Number(input.timeout_sec) || 120));
  const bridge = createDoubaoBridge({
    endpoint: input.endpoint,
    timeoutMs: timeoutSec * 1000,
    maxOutputChars: 120000,
    busyWaitMs: 0,
    maxConcurrent: 1,
  });
  const controller = new AbortController();
  let stoppedByMarker = false;
  let preflight = false;
  let submitted = false;
  let ack = null;
  const stopTimer = setInterval(() => {
    if (!stopMarker || !fs.existsSync(stopMarker) || controller.signal.aborted) return;
    stoppedByMarker = true;
    controller.abort(new Error('主人已要求停止'));
  }, 250);
  try {
    const info = await bridge.inspect({refresh: true, signal: controller.signal});
    const model = chatModel(info.models, input.model || '0');
    if (!model) {
      const detail = '豆包客户端没有可核实的目标纯对话模型；不会静默替换模型';
      mergeJournal(journal, journalBase(input, 'not-sent', detail, {code: 'model-unavailable', delivery_in_progress: false}));
      out({ok: false, code: 'model-unavailable', detail});
      return;
    }
    preflight = true;
    mergeJournal(journal, journalBase(input, 'preflight', '豆包 CDP 已完成只读预检；尚未提交上游请求', {
      evidence: {account_key: info.accountKey || null, model_id: String(model.id), model_name: String(model.name)},
    }));
    let reply = '';
    let reasoning = '';
    let completed = false;
    let usage = null;
    let streamStarted = false;
    for await (const event of bridge.stream({
      prompt: input.prompt,
      model,
      reasoningEffort: input.reasoning_effort,
      signal: controller.signal,
      accountKey: info.accountKey || undefined,
    })) {
      streamStarted = true;
      if ((event.type === 'ack' || event.type === 'text' || event.type === 'reasoning' || event.type === 'done') && !submitted) {
        submitted = true;
        mergeJournal(journal, journalBase(input, 'submitted', '豆包上游已接受请求；最终正文尚未核验'));
      }
      if (event.type === 'ack') {
        ack = {conversation_id: event.conversationId || null, section_id: event.sectionId || null};
        mergeJournal(journal, journalBase(input, 'submitted', '豆包上游已确认会话；最终正文尚未核验', {evidence: ack}));
      } else if (event.type === 'text') {
        reply += event.text;
      } else if (event.type === 'reasoning') {
        reasoning += event.text;
      } else if (event.type === 'usage') {
        usage = event.usage;
      } else if (event.type === 'done') {
        completed = true;
      } else if (event.type === 'cancelled') {
        throw Object.assign(new Error('豆包请求已取消'), {code: stoppedByMarker ? 'stopped-before-send' : 'cancelled'});
      } else if (event.type === 'error') {
        throw Object.assign(new Error(event.message || '豆包请求失败'), {code: event.code || 'DOUBAO_ERROR'});
      }
    }
    if (!completed) throw Object.assign(new Error('豆包流未明确完成；不自动重试'), {code: 'DOUBAO_INCOMPLETE'});
    if (!reply.trim()) throw Object.assign(new Error('豆包未返回文本；不会把空响应当成成功'), {code: 'DOUBAO_EMPTY_RESPONSE'});
    const evidence = {
      source: 'doubao-desktop-cdp-sse',
      endpoint: input.endpoint,
      request_marker: input.request_marker,
      conversation_id: ack?.conversation_id || null,
      section_id: ack?.section_id || null,
      account_key: info.accountKey || null,
      model_id: String(model.id),
      model_name: String(model.name),
      mode_id: String(model.modeId),
      agent_mode: model.agentMode,
      state: 'completed',
      native_completed: true,
      final_block: true,
      usage,
      prompt_chars: input.prompt.length,
      reasoning_chars: reasoning.length,
      timings_ms: {total: Date.now() - input.started_ms},
    };
    const receipt = {ok: true, code: 'replied', detail: '豆包桌面 SSE 已完成并返回最终正文', reply, evidence};
    mergeJournal(journal, {...receipt, owner_id: input.owner_id, state: 'completed',
      delivery_in_progress: false, started_ms: input.started_ms, request_marker: input.request_marker});
    out(receipt);
  } catch (error) {
    const code = error?.code || 'DOUBAO_ERROR';
    const detail = safeError(error);
    const wasStopped = stoppedByMarker || code === 'stopped-before-send';
    const uncertain = submitted || (preflight && !wasStopped);
    const state = uncertain ? 'unconfirmed' : 'not-sent';
    const resultCode = wasStopped && !submitted ? 'stopped-before-send' : uncertain ? 'delivery-unconfirmed' : (code === 'DOUBAO_ERROR' ? 'native-error' : String(code).toLowerCase());
    const resultDetail = wasStopped && !submitted ? '主人已要求停止；本条没有投递'
      : uncertain ? detail + '；上游结果不明，不会自动重发'
      : detail;
    mergeJournal(journal, journalBase(input, state, resultDetail, {
      code: resultCode,
      delivery_in_progress: false,
      evidence: {stage: preflight ? (submitted ? 'submitted' : 'preflight') : 'before-preflight', error_code: code},
    }));
    out({ok: false, code: resultCode, detail: resultDetail, evidence: {stage: preflight ? (submitted ? 'submitted' : 'preflight') : 'before-preflight', error_code: code}});
  } finally {
    clearInterval(stopTimer);
    await bridge.dispose();
  }
}

const input = await stdinJson();
try {
  if (input.action === 'status') await status(input);
  else if (input.action === 'deliver') await deliver(input);
  else out({ok: false, code: 'bad-action', detail: 'unknown action'});
} catch (error) {
  out({ok: false, code: 'bridge-error', detail: safeError(error)});
}
