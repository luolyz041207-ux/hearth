// Private WorkBuddy API adapter. Never opens another ACP writer or replays a
// failed prompt. Inspector access is loopback-only and closed when opened here.
import fs from 'node:fs';
import {execFileSync} from 'node:child_process';

const input = JSON.parse(fs.readFileSync(0, 'utf8').replace(/^\uFEFF/, ''));
const options = input.options || {};
let ws;
let openedHere = false;
let counted = false;
const userToken = crypto.randomUUID();
let call;
const started = Date.now();
let bridgeSetupMs;
let rpcStarted;
const output = value => console.log(JSON.stringify(value));
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const fetchJSON = async url => {
  const response = await fetch(url, {signal: AbortSignal.timeout(2000)});
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
};

try {
  if (process.platform !== 'win32' || !options.allow_debug_bridge) {
    throw new Error('Private WorkBuddy bridge is disabled or not on Windows');
  }
  let pid = options.daemon_pid;
  if (!Number.isSafeInteger(pid) || pid <= 0) {
    const windowsRoot = process.env.SystemRoot || process.env.windir || 'C:\\Windows';
    const powershell = windowsRoot + '\\System32\\WindowsPowerShell\\v1.0\\powershell.exe';
    const processes = JSON.parse(execFileSync(powershell, ['-NoProfile', '-Command',
      "Get-CimInstance Win32_Process -Filter \"Name='WorkBuddy.exe'\" | " +
      "Where-Object {$_.CommandLine -like '*daemon-app-server-entry.js*' -and $_.CommandLine -like '*--stdio*'} | " +
      'Select-Object -ExpandProperty ProcessId | ConvertTo-Json -Compress',
    ], {encoding: 'utf8', windowsHide: true, timeout: 30000}).trim() || '[]');
    const pids = Array.isArray(processes) ? processes : [processes];
    if (pids.length !== 1) throw new Error('Cannot uniquely identify the WorkBuddy desktop daemon');
    pid = pids[0];
  }
  if (input.action === 'health') {
    output({ok: true, code: 'daemon-present', detail: '桌面后台在；不代表已经读到或回复消息'});
  } else {
    if (!/^[0-9a-f-]{36}$/i.test(options.session_id || '')) throw new Error('Invalid target session ID');
    let targets;
    try { targets = await fetchJSON('http://127.0.0.1:9229/json/list'); } catch {}
    if (!targets) {
      process._debugProcess(pid);
      openedHere = true;
      for (let i = 0; i < 30; i++) {
        await sleep(150);
        try { targets = await fetchJSON('http://127.0.0.1:9229/json/list'); break; } catch {}
      }
    }
    const target = targets?.find(x => x.title.includes('daemon-app-server-entry.js'));
    if (!target) throw new Error('WorkBuddy diagnostics unavailable; an unrelated inspector may occupy 9229');
    const endpoint = new URL(target.webSocketDebuggerUrl);
    if (endpoint.hostname !== '127.0.0.1') throw new Error('Refusing a non-loopback diagnostic endpoint');
    ws = new WebSocket(endpoint);
    let nextId = 0;
    const pending = new Map();
    call = (method, params) => new Promise((resolve, reject) => {
      const id = ++nextId;
      const timeout = method === 'Runtime.callFunctionOn'
        ? Math.max(10000, (Number(options.timeout_sec) || 180) * 1000 - 5000)
        : (method === 'Runtime.queryObjects' ? 30000 : 10000);
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new Error(`${method} timed out; not retried, delivery unconfirmed`));
      }, timeout);
      pending.set(id, {resolve, reject, timer});
      ws.send(JSON.stringify({id, method, params}));
    });
    ws.onmessage = event => {
      const msg = JSON.parse(event.data);
      const waiter = pending.get(msg.id);
      if (!waiter) return;
      pending.delete(msg.id);
      clearTimeout(waiter.timer);
      if (msg.error) waiter.reject(new Error(msg.error.message));
      else waiter.resolve(msg.result);
    };
    ws.onclose = () => {
      for (const waiter of pending.values()) {
        clearTimeout(waiter.timer);
        waiter.reject(new Error('Diagnostic connection closed; delivery unknown'));
      }
      pending.clear();
    };
    await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
    const identity = await call('Runtime.evaluate', {expression: 'process.pid', returnByValue: true});
    if (identity.result.value !== pid) {
      openedHere = false;
      throw new Error('Diagnostic target PID does not match the WorkBuddy daemon');
    }
    // Heap discovery can trigger an expensive full GC. Do it only once per
    // daemon, not for every chat message; the bridge already owns this object.
    const cached = await call('Runtime.evaluate', {
      expression: "globalThis[Symbol.for('hearth.workbuddy.nativeBridge')]",
    });
    let bridgeObjectId = cached.result.objectId;
    if (!bridgeObjectId) {
      const proto = await call('Runtime.evaluate', {
        expression: "process.mainModule.require('./conversations.js').c.prototype",
      });
      if (proto.exceptionDetails) throw new Error('This WorkBuddy version has an incompatible private API');
      const instances = await call('Runtime.queryObjects', {prototypeObjectId: proto.result.objectId});
      const initialized = await call('Runtime.callFunctionOn', {
        objectId: instances.objects.objectId,
        functionDeclaration: function() {
          if (this.length !== 1) throw new Error('Ambiguous native conversation bridge');
          return globalThis[Symbol.for('hearth.workbuddy.nativeBridge')] = [this[0]];
        }.toString(),
      });
      if (initialized.exceptionDetails) throw new Error('Unable to cache the native conversation bridge');
      bridgeObjectId = initialized.result.objectId;
    }
    // Several helpers can share one inspector (e.g. one orphaned by a room
    // restart). Track users inside WorkBuddy; only the last one closes it.
    const ttl = ((Number(options.timeout_sec) || 180) + 60) * 1000;
    await call('Runtime.evaluate', {returnByValue: true, expression: `(() => {
      const users = globalThis[Symbol.for('hearth.inspector.users')] ??= new Map();
      users.set(${JSON.stringify(userToken)}, Date.now() + ${ttl});
      if (${openedHere}) globalThis[Symbol.for('hearth.inspector.opened')] = true;
      return users.size; })()`});
    counted = true;
    bridgeSetupMs = Date.now() - started;
    rpcStarted = Date.now();
    const result = await call('Runtime.callFunctionOn', {
      objectId: bridgeObjectId,
      functionDeclaration: (async function(arg) {
        if (this.length !== 1) throw new Error('Ambiguous native conversation bridge');
          const bridge = this[0];
          const sid = arg.action === 'recover'
            ? (arg.session_id || arg.options.recovery_session_id || arg.options.session_id) : arg.options.session_id;
        const timings = {};
        let phaseStarted = Date.now();
        const conversation = await bridge.get(sid);
        timings.session_lookup = Date.now() - phaseStarted;
        if (!conversation || conversation.info.transport !== 'local') throw new Error('Target local session not found');
        const runtimeReady = () => {
          const connection = conversation.connectionLifecycle.current;
          return Boolean(connection?.isConnected && connection.hasLiveWorker());
        };
        const wakeRuntime = async () => {
          if (runtimeReady()) return true;
          await bridge.ensureRuntime(sid);
          const deadline = Date.now() + (arg.action === 'deliver' ? 45000 : 25000);
          while (Date.now() < deadline && !runtimeReady()) {
            await new Promise(resolve => setTimeout(resolve, 300));
          }
          return runtimeReady();
        };
        const busy = () => conversation.info.hasRunningBackgroundTasks
          || conversation.info.hasActiveChildAgents || conversation.queueManager.items().length;
        const deliveryBusy = () => busy()
          || ['working', 'planning', 'pending'].includes(conversation.info.state);
        const stopped = () => {
          try {
            const marker = JSON.parse(process.mainModule.require('node:fs').readFileSync(
              arg.options.stop_marker, 'utf8'));
            return marker.message_id === (arg.action === 'cancel'
              ? arg.target_message_id : arg.message?.id);
          } catch {
            return false;
          }
        };
        const checkProtocol = async () => {
          if (deliveryBusy() || !(await wakeRuntime())) {
            return {ok: false, code: 'runtime-not-connected'};
          }
          const sendMode = () => conversation.connectionLifecycle.current.send('session/set_mode', {
            sessionId: conversation.acpSessionId,
            modeId: conversation.configManager.permissionMode || 'default',
          });
          try {
            await sendMode();
            return {ok: true, code: 'protocol-ready'};
          } catch (error) {
            const detail = String(error.message || error);
            if (!detail.includes('Server not initialized') || !detail.includes('"id":null') || deliveryBusy()) {
              return {ok: false, code: 'protocol-unavailable', detail: detail.slice(0, 180)};
            }
            const connection = conversation.connectionLifecycle.current;
            await connection.recycleRuntimeAfterFailure('hearth-before-prompt-handshake',
              error, connection.generation);
            if (deliveryBusy() || !(await wakeRuntime())) {
              return {ok: false, code: 'protocol-not-restored'};
            }
            try {
              await sendMode();
              return {ok: true, code: 'protocol-restored'};
            } catch (second) {
              return {ok: false, code: 'protocol-not-restored',
                detail: String(second.message || second).slice(0, 180)};
            }
          }
        };
          if (arg.action === 'selftest') {
            return {ok: true, code: 'bridge-ok', detail: '原生桥可用（未发送任何消息）', state: conversation.info.state,
              mode: conversation.configManager.mode, model: conversation.configManager.model,
              permission_mode: conversation.configManager.permissionMode,
              has_running_background_tasks: Boolean(conversation.info.hasRunningBackgroundTasks),
              has_active_child_agents: Boolean(conversation.info.hasActiveChildAgents),
              queued_requests: conversation.queueManager.items().length,
              background_running_count: conversation.backgroundTasks?.runningIds?.size,
              connection_state: conversation.connectionLifecycle.current?.state,
              runtime_phase: conversation.connectionLifecycle.current?.lifecycle?.phase,
              has_live_worker: Boolean(conversation.connectionLifecycle.current?.hasLiveWorker()),
              acp_session_bound: Boolean(conversation.acpSessionId)};
          }
        if (arg.action === 'cancel') {
          if (!Number.isSafeInteger(arg.target_message_id) || !stopped()) {
            return {ok: false, code: 'interrupt-refused', detail: 'No matching owner stop marker'};
          }
          const clientId = 'hearth-' + arg.target_message_id;
          let request;
          const until = Date.now() + 8000;
          do {
            request = conversation.getRequestByClientRequestId(clientId);
            if (request || conversation.info.state === 'idle') break;
            await new Promise(resolve => setTimeout(resolve, 200));
          } while (Date.now() < until);
          const current = conversation.assembler.currentId;
          if (!request || request.id !== current || request.clientRequestId !== clientId
              || !['pending', 'streaming'].includes(request.state)
              || !['working', 'planning', 'pending'].includes(conversation.info.state)) {
            return {ok: false, code: 'interrupt-refused',
              detail: 'Original Hearth request is not the active native turn'};
          }
          if (busy()) {
            return {ok: false, code: 'interrupt-refused',
              detail: 'Background work, child agents or queue cannot be attributed safely'};
          }
          await bridge.cancel(sid);
          const deadline = Date.now() + 5000;
          while (Date.now() < deadline) {
            const original = conversation.getRequestByClientRequestId(clientId);
            if (original?.state === 'cancelled') {
              return {ok: true, code: 'interrupt-confirmed', detail: '原请求已由 WorkBuddy 确认取消',
                evidence: {request_id: original.id, state: original.state}};
            }
            if (original && ['completed', 'error'].includes(original.state)) break;
            await new Promise(resolve => setTimeout(resolve, 200));
          }
          return {ok: false, code: 'interrupt-unconfirmed',
            detail: '已向原会话请求取消，但未核实终态；已执行的操作不能撤销',
            evidence: {request_id: request.id}};
        }
        if (arg.action === 'prepare') {
          if (conversation.info.hasRunningBackgroundTasks || conversation.info.hasActiveChildAgents
              || conversation.queueManager.items().length
              || !['idle', 'error'].includes(conversation.info.state)) {
            throw new Error('Original session is active; refusing to prepare its runtime');
          }
          const verified = await checkProtocol();
          const connection = conversation.connectionLifecycle.current;
          return {ok: verified.ok, code: verified.code,
            detail: verified.detail || '仅验证原会话协议；未发送消息或重放请求',
            connection_state: connection?.state, phase: connection?.lifecycle?.phase,
            has_live_worker: Boolean(connection?.hasLiveWorker())};
        }
          if (arg.action === 'configure') {
            if (conversation.info.state !== 'idle'
                || conversation.info.hasRunningBackgroundTasks
                || conversation.info.hasActiveChildAgents
                || conversation.queueManager.items().length) {
              throw new Error('Session is busy; refusing to change its mode');
            }
            await conversation.configManager.setMode('craft');
            return {ok: conversation.configManager.mode === 'craft', code: 'mode-configured',
              mode: conversation.configManager.mode, detail: '原会话已切换到 Agent 模式；未发送消息'};
          }
        if (arg.action === 'recover') {
          if (!['idle', 'error'].includes(conversation.info.state)
              || conversation.info.hasRunningBackgroundTasks
              || conversation.info.hasActiveChildAgents
              || conversation.queueManager.items().length) {
            throw new Error('Session is busy or has queued work; refusing to recycle it');
          }
          const verified = await checkProtocol();
          return {ok: verified.ok, code: verified.code,
            detail: verified.detail || '仅验证目标会话协议；未重发任务'};
        }
        if (arg.action !== 'deliver') throw new Error('Unknown bridge action');
        if (stopped()) {
          return {ok: false, code: 'stopped-before-send',
            detail: '主人已要求停止；未发送原消息'};
        }
        phaseStarted = Date.now();
        const messages = (await (await fetch(arg.room_url + '/api/messages?after=0')).json()).messages;
        timings.room_guard = Date.now() - phaseStarted;
        if (messages.some(m => m.from === arg.member && m.kind === 'say' && m.reply_to === arg.message.id)) {
          return {ok: true, code: 'already-replied', detail: '这一条已经本人回复；未重复发送'};
        }
        if (deliveryBusy()) {
          // The owner prompt has not been submitted yet. Wait briefly for the
          // original work instead of racing it or replaying a failed request.
          const waitMs = Number(arg.options.busy_wait_ms)
            || (arg.response_mode === 'chat' ? 30000 : 15000);
          const until = Date.now() + waitMs;
          while (deliveryBusy() && Date.now() < until) {
            await new Promise(resolve => setTimeout(resolve, 1000));
          }
        }
        if (deliveryBusy()) {
          return {ok: false, code: 'session-busy',
            detail: '原会话仍有前台或后台工作；本条未投递，不能安全并发'};
        }
        phaseStarted = Date.now();
        const protocol = await checkProtocol();
        if (!protocol.ok) {
          return {ok: false, code: protocol.code,
            detail: protocol.detail || '原会话协议未就绪；本条尚未投递'};
        }
        timings.protocol_preflight = Date.now() - phaseStarted;
        if (busy()) {
          return {ok: false, code: 'session-busy',
            detail: '原会话唤醒时出现新工作；本条未投递'};
        }
        phaseStarted = Date.now();
        const isChat = arg.response_mode === 'chat';
        const model = isChat ? arg.options.chat_model : arg.options.task_model;
        const fallbackModel = (isChat ? arg.options.chat_fallback_model : arg.options.task_fallback_model)
          || arg.options.fallback_model;
        const thought = (isChat ? arg.options.chat_thought_level : arg.options.task_thought_level) || 'enabled';
        const freeModels = arg.options.free_models || ['hy4flash-free'];
        const activeQuotaFallback = Boolean(arg.options.quota_fallback_active
          && fallbackModel && model === fallbackModel);
        if (arg.options.require_free_model && !activeQuotaFallback
            && (!model || !freeModels.includes(model))) {
          throw new Error('Paid model blocked: only explicitly approved free model IDs may be selected');
        }
        const mode = arg.options.chat_conversation_mode || 'craft';
        if (conversation.configManager.mode !== mode) {
          if (conversation.info.state !== 'idle'
              || conversation.info.hasRunningBackgroundTasks
              || conversation.info.hasActiveChildAgents
              || conversation.queueManager.items().length) {
            throw new Error('WorkBuddy session is busy; refusing to change its conversation mode');
          }
          await conversation.configManager.setMode(mode);
          if (conversation.configManager.mode !== mode) {
            throw new Error('WorkBuddy did not activate the requested conversation mode');
          }
        }
        if (conversation.info.state === 'idle') {
          // Hy4 is reasoning-only: "disabled" is not a supported fast path.
          // Use a real native fast model and keep each model's valid default.
          if (conversation.configManager._thoughtLevel !== thought) {
            try { await conversation.configManager.setThoughtLevel(thought); } catch {}
          }
          if (model && conversation.configManager.model !== model) {
            await conversation.configManager.setModel(model);
          }
        }
        const wantPermission = arg.options.permission_mode || 'default';
        if (wantPermission && conversation.configManager.permissionMode !== wantPermission
            && conversation.info.state !== 'working') {
          await conversation.configManager.setPermissionMode(wantPermission);
        }
        if (arg.options.require_free_model && !activeQuotaFallback
            && !freeModels.includes(conversation.configManager.model)) {
          throw new Error('Free model is not active yet; refusing to dispatch on the current paid model');
        }
        const firstTurn = conversation.requestStore.byId.size === 0;
        const prompt = (isChat ? [
          arg.persona,
          arg.message.group_context,
          arg.prompt,
          arg.options.chat_reply_rules,
          '照自己的语气自然接话，不介绍人设、外形或转发流程；别每轮套同一个开头、关心句或工程状态标签。',
          arg.action_style,
        ] : [
          firstTurn && arg.options.bootstrap_context,
          arg.persona,
          arg.message.group_brief && (arg.message.group_brief_fresh || firstTurn) && arg.message.group_brief,
          arg.message.group_context,
          arg.prompt,
          arg.options.task_reply_rules,
          arg.action_style,
        ]).filter(Boolean).join('\n\n');
        timings.prepare = Date.now() - phaseStarted;
        phaseStarted = Date.now();
        if (stopped()) {
          return {ok: false, code: 'stopped-before-send',
            detail: '主人已要求停止；未发送原消息'};
        }
        const clientId = 'hearth-' + arg.message.id + (arg.attempt ? '-r' + arg.attempt : '');
        const runPrompt = suffix => bridge.runPrompt(sid,
          [{type: 'text', text: prompt}],
          {clientRequestId: clientId + suffix});
        let turn = null;
        let primaryError = null;
        try {
          turn = await runPrompt('');
        } catch (error) {
          primaryError = error;
        }
        let fallback = null;
        const errorText = value => {
          if (value == null) return '';
          if (value instanceof Error) return value.message || String(value);
          try { return JSON.stringify(value); } catch { return String(value); }
        };
        const quotaError = text => /quota|rate.?limit|too many requests|http\s*429|\b429\b|额度|限额|次数限制|频率限制|使用量已超出|余额不足|免费额度/i.test(text || '');
        const quotaFailure = current => {
          if (!current) return false;
          if (current instanceof Error) return quotaError(errorText(current));
          const text = [current.terminalError, current.error, current.failure, current.failureReason,
            current.errorMessage, current.stopReason].map(errorText).join(' ');
          return quotaError(text);
        };
        const quotaResetAt = value => {
          const match = errorText(value).match(/(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2}) UTC\+8/i);
          if (!match) return null;
          const [, year, month, day, hour, minute, second] = match.map(Number);
          return Date.UTC(year, month - 1, day, hour - 8, minute, second);
        };
        const noNativeOutput = current => Array.isArray(current.content) && current.content.length === 0;
        const findClientTurn = clientRequestId => {
          if (typeof conversation.getRequestByClientRequestId === 'function') {
            return conversation.getRequestByClientRequestId(clientRequestId) || null;
          }
          for (const request of conversation.requestStore?.byId?.values?.() || []) {
            if (request?.clientRequestId === clientRequestId) return request;
          }
          return null;
        };
        const retryWithFallback = async first => {
          await conversation.configManager.setModel(fallbackModel);
          if (conversation.configManager.model !== fallbackModel) {
            throw new Error('Quota fallback model did not activate; refusing to retry');
          }
          turn = await runPrompt('-quota-fallback');
          fallback = {from: model, to: fallbackModel, first, client_request_id: clientId + '-quota-fallback'};
        };
        const originalAfterThrow = !turn ? findClientTurn(clientId) : null;
        if (fallbackModel && fallbackModel !== model && !turn && quotaFailure(primaryError)
            && originalAfterThrow && noNativeOutput(originalAfterThrow)) {
          const text = errorText(primaryError);
          await retryWithFallback({request_id: originalAfterThrow.requestId,
            state: originalAfterThrow.state || 'thrown', error: text.slice(0, 300),
            reset_at: quotaResetAt(primaryError)});
        } else if (fallbackModel && fallbackModel !== model && turn && turn.state === 'error'
            && noNativeOutput(turn) && quotaFailure(turn)) {
          const firstError = turn.terminalError || turn.error || turn.errorMessage;
          await retryWithFallback({request_id: turn.requestId, state: turn.state,
            error: errorText(firstError).slice(0, 300), reset_at: quotaResetAt(firstError)});
        }
        if (!turn && originalAfterThrow) turn = originalAfterThrow;
        if (!turn) throw primaryError;
        timings.model_turn = Date.now() - phaseStarted;
        // Completed native turns have typed blocks. Forward only their final
        // text block, never reasoning, progress before tools, or tool output.
        const final = turn.state === 'completed' && turn.content?.filter(
          block => block.type === 'text' && typeof block.text === 'string' && block.text.trim()).at(-1);
        const reply = final ? final.text : null;
        return {ok: Boolean(reply),
          code: reply ? 'replied' : 'native-turn-failed',
          detail: reply ? '原会话最终正文直接返回' : '原会话状态：' + turn.state + '；没有正式回答',
          owner_id: arg.message.id, request_id: turn.requestId, state: turn.state,
          reply,
          evidence: {source: 'workbuddy-native-runPrompt', request_id: turn.requestId,
            message_id: final?.messageId, requested_model: turn.requestedModel,
            response_model: turn.responseModel, state: turn.state,
            mode: arg.response_mode, conversation_mode: conversation.configManager.mode,
            quota_fallback: fallback,
            timings_ms: timings,
            prompt_chars: prompt.length, thought_level: conversation.configManager._thoughtLevel,
            permission_mode: conversation.configManager.permissionMode,
            reasoning_blocks: turn.content?.filter(b => b.type === 'reasoning').length || 0,
            reasoning_chars: turn.content?.filter(b => b.type === 'reasoning')
              .reduce((n, b) => n + (b.text?.length || 0), 0) || 0,
            tool_blocks: turn.content?.filter(b => b.type === 'tool').length || 0},
          terminal_error: turn.terminalError,
          error_field_names: turn.state === 'error'
            ? Object.keys(turn).filter(k => /error|fail|reason/i.test(k)) : undefined};
      }).toString(),
      arguments: [{value: input}],
      returnByValue: true,
      awaitPromise: true,
    });
    if (result.exceptionDetails) throw new Error(result.result.description.split('\n')[0]);
    const receipt = result.result.value;
    if (input.action === 'deliver' && receipt.evidence) {
      receipt.evidence.timings_ms = {
        bridge_setup: bridgeSetupMs, remote_rpc: Date.now() - rpcStarted,
        ...receipt.evidence.timings_ms,
      };
    }
    output({...receipt, seconds: Math.round((Date.now() - started) / 100) / 10});
  }
} catch (error) {
  output({ok: false, code: /timed out|delivery unknown/.test(error.message)
    ? 'delivery-unconfirmed' : 'native-bridge-error', detail: error.message,
    timings_ms: {bridge_setup: bridgeSetupMs ?? Date.now() - started,
      ...((rpcStarted && {remote_rpc: Date.now() - rpcStarted}) || {})}});
  process.exitCode = 1;
} finally {
  if (ws?.readyState === WebSocket.OPEN && call && (counted || openedHere)) {
    // Let this RPC response be delivered before closing the inspector listener.
    await call('Runtime.evaluate', {returnByValue: true, expression: `(() => {
      const users = globalThis[Symbol.for('hearth.inspector.users')] ??= new Map();
      users.delete(${JSON.stringify(userToken)});
      for (const [token, expires] of users) if (expires < Date.now()) users.delete(token);
      const opened = globalThis[Symbol.for('hearth.inspector.opened')] || ${openedHere};
      if (users.size || !opened) return users.size;
      globalThis[Symbol.for('hearth.inspector.opened')] = false;
      setTimeout(() => process.mainModule.require('node:inspector').close(), 100);
      return 'closing'; })()`}).catch(() => {});
  }
  ws?.close();
}
