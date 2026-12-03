package com.jieban.family;

import android.app.Activity;
import android.app.AlertDialog;
import android.Manifest;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.text.InputType;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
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
 * 服务器地址：第一次打开填写，之后记住。地址只在这台手机上，不写死编译期。
 * 也支持从命令行注入，方便演示与自动化：
 *     adb shell am start -n com.jieban.family/.MainActivity -e server http://10.0.2.2:8430
 */
public class MainActivity extends Activity {

    private static final String PREFS = "jieban";
    private static final String KEY_SERVER = "server";
    private static final String KEY_TOKEN = "device_token";
    // 演示用的家属设备凭证。生产里应该是每台手机一个、可撤销（见 README 安全模型）。
    private static final String DEVICE_TOKEN = "fam-daughter";
    private static final String FAMILY_PATH = "/family/?t=" + DEVICE_TOKEN;

    private WebView web;
    private String server = "";
    private SharedPreferences prefs;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        server = prefs.getString(KEY_SERVER, "");

        // 演示/联调时用 intent 注入，省得在手机上手输一遍
        Intent intent = getIntent();
        String injected = intent == null ? null : intent.getStringExtra("server");
        if (injected != null && !injected.trim().isEmpty()) {
            server = normalize(injected);
            prefs.edit().putString(KEY_SERVER, server).apply();
        }

        if (server.startsWith("http")) {
            openFamily();
        } else {
            showSetup("第一次打开，先填这台服务器的地址。\n它和护理站的那台电脑在同一个 Wi-Fi 里。", false);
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
        input.setHint("http://192.168.1.20:8430");
        input.setText(server);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setTextSize(17);
        root.addView(input);

        TextView tip = new TextView(this);
        tip.setText("模拟器里填 http://10.0.2.2:8430\n端口默认 8430（用 start.sh 起服务时）");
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
                    Toast.makeText(MainActivity.this, "地址要以 http:// 开头", Toast.LENGTH_SHORT).show();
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

        setContentView(root);
    }

    private void openFamily() {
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
            public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError err) {
                if (req != null && req.isForMainFrame()) {
                    showSetup("连不上 " + server + "。\n确认那台电脑上服务开着、手机和它在同一个 Wi-Fi。", true);
                }
            }
        });

        // 便利：接上电脑时可以用 chrome://inspect 调这个 WebView
        WebView.setWebContentsDebuggingEnabled(true);

        setContentView(web);
        web.loadUrl(server + FAMILY_PATH);
        startPush();
    }

    /**
     * 起常驻连接：App 在后台也能收到交接单、待确认、呼叫处理结果。
     *
     * 这是自建推送的代价：Android 要求这种前台服务必须有一条常驻通知。
     * 不这样做就只能靠 FCM / 厂商通道，而它们在国内机型上不可用。
     */
    private void startPush() {
        prefs.edit().putString(KEY_TOKEN, DEVICE_TOKEN).apply();

        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 4101);
        }

        Intent service = new Intent(this, PushService.class);
        // 换了服务器就把旧连接停掉，否则它还在对着上一台机器轮询
        stopService(service);
        if (Build.VERSION.SDK_INT >= 26) {
            startForegroundService(service);
        } else {
            startService(service);
        }
    }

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

    private int dp(int v) {
        return (int) TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v,
                getResources().getDisplayMetrics());
    }
}
