package app.hearth.account;

import android.app.Activity;
import android.app.AlertDialog;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.Bundle;
import android.text.InputFilter;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.security.GeneralSecurityException;
import java.text.DateFormat;
import java.util.Date;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class AccountActivity extends Activity {
    private static final int BG = Color.rgb(19, 20, 24);
    private static final int PANEL = Color.rgb(28, 30, 36);
    private static final int INK = Color.rgb(236, 234, 229);
    private static final int MUTED = Color.rgb(172, 175, 185);
    private static final int AMBER = Color.rgb(255, 198, 126);

    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private AccountVault vault;
    private String origin, token, username;
    private long expiresAt;
    private boolean pending, creating;
    private TextView title, status;
    private EditText nameField, passwordField;
    private CheckBox remember;
    private Button submit, toggle, verify, logout, logoutAll, server;

    @Override public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        vault = new AccountVault(this);
        try {
            origin = AccountHttp.origin(vault.origin(), BuildConfig.DEBUG);
        } catch (IllegalArgumentException ignored) {
            origin = "";
        }
        if (!origin.isEmpty()) token = vault.load(origin);
        buildUi();
        if (origin.isEmpty()) setStatus("先设置 Hearth 账号服务地址。");
        render();
        if (token != null) refresh();
    }

    @Override protected void onResume() {
        super.onResume();
        if (token != null && !pending) refresh();
    }

    @Override protected void onDestroy() {
        network.shutdownNow();
        super.onDestroy();
    }

    private int dp(int n) { return (int) (n * getResources().getDisplayMetrics().density + .5f); }

    private GradientDrawable surface(int color, int radius) {
        GradientDrawable background = new GradientDrawable();
        background.setColor(color);
        background.setCornerRadius(dp(radius));
        return background;
    }

    private TextView text(String value, int size, int color, boolean bold) {
        TextView label = new TextView(this);
        label.setText(value);
        label.setTextSize(size);
        label.setTextColor(color);
        if (bold) label.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        return label;
    }

    private void add(LinearLayout column, View view, int gap) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.topMargin = dp(gap);
        column.addView(view, params);
    }

    private Button button(String caption, boolean primary, Runnable action) {
        Button view = new Button(this);
        view.setAllCaps(false);
        view.setText(caption);
        view.setTextSize(15);
        view.setTextColor(primary ? Color.rgb(20, 33, 60) : INK);
        view.setMinHeight(dp(48));
        view.setMinimumHeight(dp(48));
        view.setBackground(surface(primary ? Color.rgb(154, 185, 255) : Color.rgb(45, 49, 61), 12));
        view.setOnClickListener(v -> action.run());
        return view;
    }

    private EditText field(String name, int type, int length) {
        EditText input = new EditText(this);
        input.setHint(name);
        input.setContentDescription(name);
        input.setTextColor(INK);
        input.setHintTextColor(MUTED);
        input.setTextSize(16);
        input.setSingleLine();
        input.setInputType(type);
        input.setFilters(new InputFilter[]{new InputFilter.LengthFilter(length)});
        input.setPadding(dp(12), dp(12), dp(12), dp(12));
        input.setBackground(surface(Color.rgb(35, 38, 46), 10));
        input.setSaveEnabled(false);
        return input;
    }

    private void buildUi() {
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(BG);
        scroll.setOnApplyWindowInsetsListener((view, window) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                Insets bars = window.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                Insets keyboard = window.getInsets(WindowInsets.Type.ime());
                view.setPadding(bars.left, bars.top, bars.right, Math.max(bars.bottom, keyboard.bottom));
            }
            return window;
        });
        LinearLayout body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        body.setGravity(Gravity.CENTER_HORIZONTAL);
        body.setPadding(dp(22), dp(32), dp(22), dp(24));
        scroll.addView(body);
        ImageView icon = new ImageView(this);
        icon.setImageResource(R.drawable.hearth_icon);
        body.addView(icon, new LinearLayout.LayoutParams(dp(49), dp(49)));
        TextView brand = text("Hearth", 28, INK, true);
        brand.setGravity(Gravity.CENTER);
        add(body, brand, 9);
        TextView tagline = text("同一个账号，连接你的设备", 14, MUTED, false);
        tagline.setGravity(Gravity.CENTER);
        add(body, tagline, 4);
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(dp(16), dp(18), dp(16), dp(18));
        card.setBackground(surface(PANEL, 16));
        add(body, card, 22);
        title = text("登录 Hearth", 20, INK, true);
        add(card, title, 0);
        status = text("", 14, AMBER, false);
        add(card, status, 8);
        nameField = field("账号名", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS, 32);
        nameField.setAutofillHints(View.AUTOFILL_HINT_USERNAME);
        add(card, nameField, 13);
        passwordField = field("密码", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD, 256);
        passwordField.setAutofillHints(View.AUTOFILL_HINT_PASSWORD);
        add(card, passwordField, 8);
        remember = new CheckBox(this);
        remember.setText("在此手机保留登录");
        remember.setTextColor(INK);
        remember.setChecked(true);
        add(card, remember, 4);
        submit = button("登录", true, this::submit);
        add(card, submit, 5);
        toggle = button("创建账号", false, this::toggle);
        add(card, toggle, 8);
        verify = button("重新核验", true, this::refresh);
        add(card, verify, 8);
        logout = button("退出本机", false, () -> signOut(false));
        add(card, logout, 8);
        logoutAll = button("退出所有设备", false, () ->
                new AlertDialog.Builder(this).setTitle("退出所有设备")
                        .setMessage("结束该账号的所有设备登录？本机房间不会被改动。")
                        .setNegativeButton("取消", null).setPositiveButton("退出", (d, w) -> signOut(true)).show());
        add(card, logoutAll, 8);
        server = button("账号服务地址", false, this::editServer);
        add(body, server, 12);
        TextView notice = text("账号登录不代表已配对，也不会自动获得房间权限。", 13, MUTED, false);
        notice.setGravity(Gravity.CENTER);
        add(body, notice, 14);
        setContentView(scroll);
    }

    private void editServer() {
        if (pending || token != null) return;
        EditText value = field("https://账号服务域名", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI, 512);
        value.setText(origin);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("账号服务地址").setView(value)
                .setNegativeButton("取消", null).setPositiveButton("保存", null).create();
        dialog.setOnShowListener(n -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            try {
                String validated = AccountHttp.origin(value.getText().toString(), BuildConfig.DEBUG);
                if (!vault.setOrigin(validated)) {
                    value.setError("未能保存地址，请重试。");
                    return;
                }
                origin = validated;
                setStatus("");
                render();
                dialog.dismiss();
            } catch (IllegalArgumentException invalid) {
                value.setError("请填写 HTTPS 来源地址，不含路径、参数或凭据。");
            }
        }));
        dialog.show();
    }

    private void toggle() {
        creating = !creating;
        passwordField.getText().clear();
        passwordField.setAutofillHints(creating ? "newPassword" : View.AUTOFILL_HINT_PASSWORD);
        setStatus(creating ? "账号名使用字母和数字等，密码至少 12 个字符。" : "");
        render();
    }

    private void refresh() {
        if (token != null && !pending) perform(AccountHttp.Action.ME, null, token, false);
    }

    private void submit() {
        if (pending || origin.isEmpty() || token != null) return;
        String name = nameField.getText().toString().trim();
        String password = passwordField.getText().toString();
        if (name.isEmpty() || password.isEmpty()) {
            setStatus("请填写账号名和密码。");
            return;
        }
        JSONObject data = new JSONObject();
        try {
            data.put("username", name);
            data.put("password", password);
        } catch (JSONException invalid) {
            setStatus("表单内容无效。");
            return;
        }
        passwordField.getText().clear();
        perform(creating ? AccountHttp.Action.REGISTER : AccountHttp.Action.LOGIN, data.toString(), null,
                remember.isChecked());
    }

    private void signOut(boolean allDevices) {
        if (!pending && token != null) {
            perform(allDevices ? AccountHttp.Action.LOGOUT_ALL : AccountHttp.Action.LOGOUT, null, token, false);
        }
    }

    private void perform(AccountHttp.Action action, String data, String bearer, boolean retain) {
        pending = true;
        setStatus("正在连接账号服务…");
        render();
        String endpoint = origin;
        network.execute(() -> {
            AccountHttp.Result result = null;
            try {
                result = AccountHttp.call(endpoint, action, data, bearer);
            } catch (IOException ignored) {
                // TLS and network failures never bypass validation or send to a different server.
            }
            AccountHttp.Result response = result;
            runOnUiThread(() -> {
                if (!isFinishing() && !isDestroyed()) finishRequest(action, response, retain);
            });
        });
    }

    private void finishRequest(AccountHttp.Action action, AccountHttp.Result result, boolean retain) {
        pending = false;
        boolean signingOut = action == AccountHttp.Action.LOGOUT || action == AccountHttp.Action.LOGOUT_ALL;
        boolean establishing = action == AccountHttp.Action.LOGIN || action == AccountHttp.Action.REGISTER;
        if (result == null) {
            if (action == AccountHttp.Action.ME) username = null;
            setStatus(signingOut ? "无法确认退出，请检查网络后重试。" : "连接不到账号服务，检查网络后再试。");
            render();
            return;
        }
        if (result.status == 401 && !establishing) {
            forget(action == AccountHttp.Action.ME ? "登录已失效，请重新登录。"
                    : action == AccountHttp.Action.LOGOUT_ALL ? "本机登录已失效，未能确认其他设备退出。" : "已退出登录。");
            render();
            return;
        }
        try {
            JSONObject payload = new JSONObject(result.body);
            if (result.status / 100 != 2 || !payload.optBoolean("ok")) {
                if (action == AccountHttp.Action.ME) username = null;
                setStatus(errorMessage(payload.optString("error")));
            } else if (signingOut) {
                forget(action == AccountHttp.Action.LOGOUT_ALL ? "已退出所有设备。" : "已退出登录。");
            } else {
                JSONObject user = payload.getJSONObject("user");
                String name = user.getString("username");
                long expiry = payload.getLong("expires_at");
                if (!user.getString("id").matches("[0-9a-f]{32}") || !name.matches("[a-z0-9][a-z0-9_-]{2,31}")
                        || expiry <= 0 || expiry >= 4102444800L) throw new JSONException("Invalid account");
                if (establishing) {
                    String issued = payload.getString("token");
                    if (!AccountHttp.TOKEN.matcher(issued).matches()) throw new JSONException("Invalid token");
                    token = issued;
                }
                username = name;
                expiresAt = expiry;
                setStatus("登录有效至 " + DateFormat.getDateInstance().format(new Date(expiresAt * 1000)));
                if (establishing) {
                    try {
                        if (retain) vault.save(origin, token);
                        else if (!vault.clear()) throw new IOException("Could not clear session");
                    } catch (GeneralSecurityException | IOException problem) {
                        setStatus("已登录，但系统未能保留登录。");
                    }
                }
            }
        } catch (JSONException invalid) {
            if (action == AccountHttp.Action.ME) username = null;
            setStatus("账号服务响应无效。");
        }
        render();
    }

    private void forget(String reason) {
        token = username = null;
        creating = false;
        setStatus(vault.clear() ? reason : reason + " 未能清除本机已失效的凭据。");
    }

    private void setStatus(String message) { status.setText(message); }

    private void render() {
        boolean credentials = !origin.isEmpty() && token == null;
        title.setText(username != null ? "已登录  @" + username : token != null ? "登录状态待核验"
                : creating ? "创建 Hearth 账号" : "登录 Hearth");
        submit.setText(creating ? "注册并登录" : "登录");
        toggle.setText(creating ? "返回登录" : "创建账号");
        for (View view : new View[]{nameField, passwordField, remember, submit, toggle}) {
            show(view, credentials);
        }
        show(verify, token != null && username == null);
        show(logout, token != null);
        show(logoutAll, username != null);
        show(server, token == null);
    }

    private void show(View view, boolean visible) {
        view.setVisibility(visible ? View.VISIBLE : View.GONE);
        view.setEnabled(!pending);
    }

    private String errorMessage(String error) {
        switch (error) {
            case "invalid_username": return "账号须为 3–32 位字母、数字、下划线或短横线，首位须为字母或数字。";
            case "invalid_password": return "密码须为 12–128 个字符，不能全为空白。";
            case "invalid_credentials": return "账号名或密码不正确。";
            case "username_unavailable": return "这个账号名不可用，请换一个。";
            case "registration_closed": return "当前服务未开放注册。";
            case "rate_limited": return "尝试次数过多，请稍后再试。";
            case "server_busy": return "账号服务繁忙，请稍后再试。";
            default: return "账号服务未确认操作，请重试。";
        }
    }
}
