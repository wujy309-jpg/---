package com.jieban.family;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * 家属提醒的常驻连接。
 *
 * 为什么不是 FCM：FCM 需要 Google Play 服务，中国大陆机型普遍不可用；厂商通道
 * （小米/华为/OPPO/vivo）各要一套 SDK 和应用登记，离线环境也接不了。所以这里
 * 自己维持一条到护理站服务器的长轮询：App 在前台、后台、被切走都还能收到，
 * 代价是必须常驻一个前台服务——通知栏里会一直有一条「正在接收提醒」，这是
 * 自建推送的诚实成本，不能藏。
 *
 * 拿到新通知就发本地通知；点开回到家属端页面。游标存在本地，重启不重复打扰。
 *
 * ⚠️ 现在**没有启用**：MainActivity 不再启动它，AndroidManifest 里也去掉了
 * service 声明与前台服务/通知权限。原因是它换会话打的是 POST /api/session，
 * 这个接口在「凭证不再走 URL」那轮被删了（现在会回 403 CSRF），开着只会让
 * 家属白授权一次通知权限、后台每 2–30 秒空转重试。要恢复推送，得先在服务端
 * 设计一个「每台手机一个、可撤销」的设备会话（邀请码换设备凭证，Bearer 调
 * /api/notify），再把这行注释和 manifest 一起打开。
 *
 * 边界（写在 README 里，不假装没有）：
 *   - 用户「强行停止」或厂商省电策略杀进程后，这条连接就断了；要真正穿透，
 *     得上 FCM 或厂商通道。
 *   - 断网时按 2s→30s 退避重试，恢复后自动续上。
 */
public class PushService extends Service {

    static final String CHANNEL_ALERTS = "family_alerts";
    static final String CHANNEL_SERVICE = "family_service";
    static final int SERVICE_ID = 1001;
    static final String PREFS = "jieban";
    static final String KEY_SERVER = "server";
    static final String KEY_TOKEN = "device_token";
    static final String KEY_CURSOR = "notify_cursor";

    private volatile boolean running = false;
    private Thread worker;

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        createChannels();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(SERVICE_ID, serviceNotification(),
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } else {
            startForeground(SERVICE_ID, serviceNotification());
        }
        if (!running) {
            running = true;
            worker = new Thread(new Runnable() {
                @Override
                public void run() {
                    pollLoop();
                }
            }, "jieban-push");
            worker.start();
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        running = false;
        if (worker != null) {
            worker.interrupt();
        }
        super.onDestroy();
    }

    private void createChannels() {
        if (Build.VERSION.SDK_INT < 26) {
            return;
        }
        NotificationManager nm = getSystemService(NotificationManager.class);
        NotificationChannel alerts = new NotificationChannel(CHANNEL_ALERTS, "家属提醒",
                NotificationManager.IMPORTANCE_HIGH);
        alerts.setDescription("交接单生成、需要你确认的事、呼叫处理结果");
        nm.createNotificationChannel(alerts);

        NotificationChannel service = new NotificationChannel(CHANNEL_SERVICE, "后台连接",
                NotificationManager.IMPORTANCE_LOW);
        service.setDescription("保持与护理站服务器的连接，用来接收提醒");
        service.setShowBadge(false);
        nm.createNotificationChannel(service);
    }

    private Notification serviceNotification() {
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class),
                PendingIntent.FLAG_UPDATE_CURRENT | pendingImmutable());
        Notification.Builder b = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(this, CHANNEL_SERVICE)
                : new Notification.Builder(this);
        return b.setSmallIcon(R.drawable.ic_notify)
                .setContentTitle("接班 · 家属")
                .setContentText("正在接收护理站的提醒")
                .setOngoing(true)
                .setContentIntent(open)
                .build();
    }

    private int pendingImmutable() {
        return Build.VERSION.SDK_INT >= 23 ? PendingIntent.FLAG_IMMUTABLE : 0;
    }

    /* ───────────── 长轮询 ───────────── */

    private void pollLoop() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String server = prefs.getString(KEY_SERVER, "");
        if (server == null || server.isEmpty()) {
            stopSelf();
            return;
        }
        String deviceToken = prefs.getString(KEY_TOKEN, "fam-daughter");
        String sid = null;
        int backoff = 2000;

        while (running) {
            try {
                if (sid == null) {
                    sid = login(server, deviceToken);
                    if (sid == null) {
                        throw new IllegalStateException("换不到会话");
                    }
                }
                int after = prefs.getInt(KEY_CURSOR, 0);
                JSONObject resp = getJson(server + "/api/notify?after=" + after + "&wait=1", sid, 35000);
                if (resp == null) {
                    sid = null;
                    throw new IllegalStateException("订阅失败");
                }
                JSONArray items = resp.optJSONArray("items");
                int cursor = after;
                if (items != null) {
                    for (int i = 0; i < items.length(); i++) {
                        JSONObject item = items.getJSONObject(i);
                        postAlert(item);
                        cursor = Math.max(cursor, item.optInt("id", cursor));
                    }
                }
                if (cursor != after) {
                    prefs.edit().putInt(KEY_CURSOR, cursor).apply();
                }
                backoff = 2000;
            } catch (InterruptedException interrupted) {
                break;
            } catch (Exception e) {
                if (!running) {
                    break;
                }
                sid = null;
                try {
                    Thread.sleep(backoff);
                } catch (InterruptedException interrupted) {
                    break;
                }
                backoff = Math.min(backoff * 2, 30000);
            }
        }
    }

    private String login(String server, String deviceToken) throws Exception {
        HttpURLConnection conn = open(server + "/api/session", "POST", null);
        conn.setRequestProperty("Content-Type", "application/json");
        conn.setDoOutput(true);
        byte[] body = ("{\"token\":\"" + deviceToken + "\"}").getBytes(StandardCharsets.UTF_8);
        OutputStream out = conn.getOutputStream();
        out.write(body);
        out.close();
        if (conn.getResponseCode() != 200) {
            conn.disconnect();
            return null;
        }
        JSONObject json = readJson(conn);
        conn.disconnect();
        return json == null ? null : json.optString("sid", null);
    }

    private JSONObject getJson(String url, String sid, int timeoutMs) throws Exception {
        HttpURLConnection conn = open(url, "GET", sid);
        conn.setReadTimeout(timeoutMs);
        int code = conn.getResponseCode();
        if (code == 401) {
            conn.disconnect();
            return null;
        }
        if (code != 200) {
            conn.disconnect();
            throw new IllegalStateException("HTTP " + code);
        }
        JSONObject json = readJson(conn);
        conn.disconnect();
        return json;
    }

    private HttpURLConnection open(String url, String method, String sid) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        conn.setRequestMethod(method);
        conn.setConnectTimeout(8000);
        conn.setReadTimeout(35000);
        conn.setRequestProperty("Accept", "application/json");
        if (sid != null) {
            conn.setRequestProperty("Authorization", "Bearer " + sid);
        }
        return conn;
    }

    private JSONObject readJson(HttpURLConnection conn) throws Exception {
        InputStream in = conn.getInputStream();
        BufferedReader reader = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8));
        StringBuilder sb = new StringBuilder();
        String line;
        while ((line = reader.readLine()) != null) {
            sb.append(line);
        }
        reader.close();
        return sb.length() == 0 ? null : new JSONObject(sb.toString());
    }

    private void postAlert(JSONObject item) {
        String title = item.optString("title", "接班 · 家属");
        String body = item.optString("body", "");
        int id = item.optInt("id", 0);

        PendingIntent open = PendingIntent.getActivity(this, id,
                new Intent(this, MainActivity.class),
                PendingIntent.FLAG_UPDATE_CURRENT | pendingImmutable());

        Notification.Builder b = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(this, CHANNEL_ALERTS)
                : new Notification.Builder(this);
        b.setSmallIcon(R.drawable.ic_notify)
                .setContentTitle(title)
                .setContentText(body)
                .setStyle(new Notification.BigTextStyle().bigText(body))
                .setAutoCancel(true)
                .setContentIntent(open)
                .setWhen(System.currentTimeMillis());
        if (Build.VERSION.SDK_INT >= 21) {
            b.setCategory(Notification.CATEGORY_MESSAGE);
        }

        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        nm.notify(2000 + id, b.build());
    }
}
