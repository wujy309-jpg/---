package com.jieban.family;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.PermissionRequest;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceResponse;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

/**
 * 家属端外壳。
 *
 * 它本身不含任何业务逻辑：页面由护理站的服务器提供，这个壳只做三件事——
 * 记住服务器地址、把同一份 Web 页面装进 WebView、处理返回键。
 *
 * 为什么是壳而不是原生重写：家属一天看一次，真值全在服务端；两套 UI 意味着
 * 两处改文案、两处修 bug。壳能保证「家属看到的和护理员看到的是同一份数据」。
 *
 * 服务器地址：有编译期默认值（Config.DEFAULT_SERVER），所以装完打开就能用；
 * 家属扫邀请二维码时，链接里的 host 会覆盖这个默认值——LAN 部署、换机器都不用重装。
 * 页面里的「换服务器」也仍然可以手改，只在这台手机上生效。
 * 也支持从命令行注入，方便演示与自动化：
 *     adb shell am start -n com.jieban.family/.MainActivity -e server http://10.0.2.2:8430
 *     adb shell am start -a android.intent.action.VIEW -d "https://主机/join?code=xxxx" 
 */
public class MainActivity extends Activity {

    private static final String PREFS = "jieban";
    private static final String KEY_SERVER = "server";
    // 家属的入口是「用邀请码进」，不是员工登录页：打开就是填码那一屏。
    // 以前这里还拼过设备凭证，服务端在「凭证不再走 URL」那轮删掉了，别再加回来。
    private static final String FAMILY_PATH = "/join";

    private WebView web;
    private String server = "";
    // 扫码进来时带着完整链接（含邀请码）：这次直接打开它，页面上就不用再填码。
    private String joinUrl = "";
    private SharedPreferences prefs;

    // 打开页面时先给一句「正在连接」，超时就把设置页顶上来。
    // 没有这两样，连不上时用户看到的就是一块白屏——分不清是在加载、还是已经死了。
    private TextView status;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private boolean pageDone = false;
    private static final int CONNECT_TIMEOUT_MS = 15000;
    private static final int CAMERA_REQUEST = 0x0CA1;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        server = prefs.getString(KEY_SERVER, "");
        if (server.isEmpty()) {
            // 第一次打开：不填地址，直接用预置的那台。家属只需要扫一次码。
            server = Config.DEFAULT_SERVER;
        }

        // 演示/联调时用 intent 注入，省得在手机上手输一遍
        Intent intent = getIntent();
        String injected = intent == null ? null : intent.getStringExtra("server");
        if (injected != null && !injected.trim().isEmpty()) {
            server = normalize(injected);
            prefs.edit().putString(KEY_SERVER, server).apply();
        }
        // 扫码进来的：链接里已经有服务器和邀请码
        if (intent != null) {
            takeLink(intent.getData());
        }

        if (server.startsWith("http")) {
            openFamily();
        } else {
            showSetup("第一次打开，先填这台服务器的地址。\n它和护理站的那台电脑在同一个 Wi-Fi 里。", false);
        }
        ensureCameraPermission();
    }

    /** 端内扫码要用相机。先问一次，后面 WebView 的 getUserMedia 才拿得到权限。 */
    private void ensureCameraPermission() {
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.CAMERA}, CAMERA_REQUEST);
        }
    }

    private String normalize(String raw) {
        String s = raw == null ? "" : raw.trim();
        if (s.isEmpty()) {
            return "";
        }
        if (!s.startsWith("http://") && !s.startsWith("https://")) {
            s = "http://" + s;
        }
        while (s.endsWith("/")) {
            s = s.substring(0, s.length() - 1);
        }
        return s;
    }

    /** 设置页。reason 非空时显示在输入框上方（比如连不上的原因）。 */
    private void showSetup(String reason, boolean canCancel) {
        if (web != null) {
            ((ViewGroup) web.getParent()).removeView(web);
            web.destroy();
            web = null;
        }

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.parseColor("#F4EEE0"));
        int pad = dp(28);
        root.setPadding(pad, dp(56), pad, pad);

        TextView title = new TextView(this);
        title.setText("接班 · 家属");
        title.setTextSize(26);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setTextColor(Color.parseColor("#2A231D"));
        root.addView(title);

        TextView hint = new TextView(this);
        hint.setText(reason == null ? "" : reason);
        hint.setTextSize(15);
        hint.setLineSpacing(0, 1.35f);
        hint.setTextColor(Color.parseColor("#6F6558"));
        hint.setPadding(0, dp(10), 0, dp(18));
        root.addView(hint);

        final EditText input = new EditText(this);
        input.setHint("https://jieban.saidao.asia");
        input.setText(server);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setTextSize(17);
        root.addView(input);

        TextView tip = new TextView(this);
        tip.setText("线上填 https://jieban.saidao.asia（走 HTTPS，推荐）\n本机联调：模拟器填 http://10.0.2.2:8430，真机填 http://<这台电脑的局域网 IP>:8430");
        tip.setTextSize(13);
        tip.setTextColor(Color.parseColor("#998E7D"));
        tip.setPadding(0, dp(10), 0, dp(20));
        root.addView(tip);

        Button go = new Button(this);
        go.setText("打开");
        go.setTextSize(17);
        go.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                String got = normalize(input.getText().toString());
                if (!got.startsWith("http")) {
                    Toast.makeText(MainActivity.this, "地址要以 http:// 或 https:// 开头", Toast.LENGTH_SHORT).show();
                    return;
                }
                server = got;
                prefs.edit().putString(KEY_SERVER, server).apply();
                openFamily();
            }
        });
        root.addView(go, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        if (canCancel) {
            Button cancel = new Button(this);
            cancel.setText("取消");
            cancel.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    if (web != null) {
                        setContentView(web);
                    } else {
                        finish();
                    }
                }
            });
            root.addView(cancel);
        }

        // 底部写清版本与当前地址：出问题时让用户能念出来，不用猜自己装的是哪一版。
        TextView ver = new TextView(this);
        ver.setText("版本 " + versionName() + " · "
                + (server.isEmpty() ? "还没有服务器地址" : server));
        ver.setTextSize(12);
        ver.setTextColor(Color.parseColor("#B0A695"));
        ver.setPadding(0, dp(28), 0, 0);
        root.addView(ver);

        setContentView(root);
    }

    /**
     * 从 /join?code=... 的链接里同时取出「服务器」和「邀请码」。
     *
     * 这一步是家属体验的关键：装完 App 后再让他手打 IP 和 10 位邀请码，
     * 大多数人会在这里放弃。链接里本来就有这两样东西，照抄就行。
     */
    private void takeLink(Uri uri) {
        if (uri == null) {
            return;
        }
        String scheme = uri.getScheme();
        if (scheme == null || !("http".equals(scheme) || "https".equals(scheme))) {
            return;
        }
        String host = uri.getHost();
        if (host == null || host.trim().isEmpty()) {
            return;
        }
        server = scheme + "://" + host + (uri.getPort() > 0 ? ":" + uri.getPort() : "");
        prefs.edit().putString(KEY_SERVER, server).apply();
        String path = uri.getPath() == null ? "" : uri.getPath();
        if (path.startsWith(FAMILY_PATH)) {
            joinUrl = uri.toString();
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (intent == null || intent.getData() == null) {
            return;
        }
        takeLink(intent.getData());
        openFamily();
    }

    private String versionName() {
        try {
            return getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (Exception exc) {
            return "?";
        }
    }

    private void openFamily() {
        pageDone = false;
        ui.removeCallbacks(connectWatchdog);
        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);          // sessionStorage：会话 id 存在这里
        s.setDatabaseEnabled(true);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setSupportZoom(false);
        s.setMediaPlaybackRequiresUserGesture(false);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                // 站外链接交给系统浏览器，别把家属困在壳里
                if (url != null && url.startsWith(server)) {
                    return false;
                }
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
                } catch (Exception ignored) {
                }
                return true;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                pageDone = true;
                ui.removeCallbacks(connectWatchdog);
                if (status != null) {
                    status.setVisibility(View.GONE);
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError err) {
                if (req != null && req.isForMainFrame()) {
                    ui.removeCallbacks(connectWatchdog);
                    String why = (err == null || err.getDescription() == null)
                            ? "" : ("（" + err.getDescription() + "）");
                    showSetup("连不上 " + server + why
                            + "\n确认服务开着、这台手机能打开同一个地址。", true);
                }
            }

            @Override
            public void onReceivedHttpError(WebView view, WebResourceRequest req,
                                            WebResourceResponse resp) {
                // 4xx/5xx 时 WebView 默认还是白屏，这里把它变成一句话。
                if (req != null && req.isForMainFrame()) {
                    ui.removeCallbacks(connectWatchdog);
                    int code = resp == null ? 0 : resp.getStatusCode();
                    showSetup("服务器回了一个 " + code + "。\n" + server
                            + " 这个地址可能不是接班的服务，点『换服务器』核对一下。", true);
                }
            }
        });

        // 端内扫码：页面里的 getUserMedia 会先走到这里；只有拿到系统相机权限才放行。
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        boolean wantsVideo = false;
                        for (String resource : request.getResources()) {
                            if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(resource)) {
                                wantsVideo = true;
                                break;
                            }
                        }
                        if (wantsVideo && checkSelfPermission(Manifest.permission.CAMERA)
                                == PackageManager.PERMISSION_GRANTED) {
                            request.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
                        } else {
                            request.deny();
                        }
                    }
                });
            }
        });

        // 便利：接上电脑时可以用 chrome://inspect 调这个 WebView
        WebView.setWebContentsDebuggingEnabled(true);

        // WebView 之上压一行状态字：加载中看得见，连不上 15 秒后直接给设置页。
        FrameLayout shell = new FrameLayout(this);
        shell.addView(web, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        status = new TextView(this);
        status.setText("正在连接 " + server + " …");
        status.setTextSize(15);
        status.setTextColor(Color.parseColor("#6F6558"));
        status.setPadding(dp(24), dp(56), dp(24), dp(24));
        shell.addView(status, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        setContentView(shell);
        String target = joinUrl.isEmpty() ? server + FAMILY_PATH : joinUrl;
        joinUrl = "";
        web.loadUrl(target);
        ui.postDelayed(connectWatchdog, CONNECT_TIMEOUT_MS);
    }

    /** 15 秒还没收到第一页：不再让用户对着白屏猜。 */
    private final Runnable connectWatchdog = new Runnable() {
        @Override
        public void run() {
            if (pageDone) {
                return;
            }
            showSetup("等了 " + (CONNECT_TIMEOUT_MS / 1000) + " 秒还没打开 " + server
                    + "。\n要么这台机器连不上它（换个网络试试），要么地址不对（点『换服务器』重填）。", true);
        }
    };

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK) {
            if (web != null && web.canGoBack()) {
                web.goBack();
                return true;
            }
            // 页面里退不回去了：给一个「换服务器」的出口，不然只能在设置里清数据
            new AlertDialog.Builder(this)
                    .setTitle("接班 · 家属")
                    .setMessage("要离开，还是换一台服务器？")
                    .setPositiveButton("换服务器", new android.content.DialogInterface.OnClickListener() {
                        @Override
                        public void onClick(android.content.DialogInterface d, int w) {
                            showSetup("", true);
                        }
                    })
                    .setNegativeButton("退出", new android.content.DialogInterface.OnClickListener() {
                        @Override
                        public void onClick(android.content.DialogInterface d, int w) {
                            finish();
                        }
                    })
                    .setNeutralButton("留下", null)
                    .show();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == CAMERA_REQUEST && (grantResults.length == 0
                || grantResults[0] != PackageManager.PERMISSION_GRANTED)) {
            Toast.makeText(this, "没有相机权限，扫码时请手动输入邀请码", Toast.LENGTH_LONG).show();
        }
    }

    private int dp(int v) {
        return (int) TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v,
                getResources().getDisplayMetrics());
    }
}
