package com.xiaozhi.remote;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.net.Network;
import android.net.RouteInfo;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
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

import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.URL;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

public class MainActivity extends Activity {
    private static final String PREFS = "xiaozhi_remote";
    private static final String KEY_URL = "brain_url";
    private static final int REQ_FILE = 1001;

    private WebView webView;
    private LinearLayout offlineBox;
    private EditText urlInput;
    private TextView statusTxt;
    private ValueCallback<Uri[]> fileCallback;
    private String activeUrl = "";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.parseColor("#0B0D12"));

        webView = new WebView(this);
        webView.setBackgroundColor(Color.parseColor("#0B0D12"));
        WebSettings ws = webView.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setDatabaseEnabled(true);
        ws.setCacheMode(WebSettings.LOAD_NO_CACHE);
        ws.setAllowFileAccess(true);
        ws.setMediaPlaybackRequiresUserGesture(false);

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                offlineBox.setVisibility(View.GONE);
                webView.setVisibility(View.VISIBLE);
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError err) {
                if (req != null && req.isForMainFrame()) {
                    showOffline("Không kết nối được tới " + (activeUrl.isEmpty() ? "Brain" : activeUrl));
                }
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> cb, FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = cb;
                try {
                    startActivityForResult(params.createIntent(), REQ_FILE);
                    return true;
                } catch (Exception e) {
                    fileCallback = null;
                    return false;
                }
            }
        });

        offlineBox = new LinearLayout(this);
        offlineBox.setOrientation(LinearLayout.VERTICAL);
        offlineBox.setGravity(Gravity.CENTER);
        offlineBox.setPadding(48, 48, 48, 48);
        offlineBox.setBackgroundColor(Color.parseColor("#0B0D12"));

        TextView title = new TextView(this);
        title.setText("Xiaozhi Remote");
        title.setTextColor(Color.WHITE);
        title.setTextSize(22f);
        title.setGravity(Gravity.CENTER);
        offlineBox.addView(title);

        statusTxt = new TextView(this);
        statusTxt.setText("Đang tự dò Mi 10S / PC Brain trên Wi-Fi...");
        statusTxt.setTextColor(Color.parseColor("#94A3B8"));
        statusTxt.setTextSize(14f);
        statusTxt.setGravity(Gravity.CENTER);
        statusTxt.setPadding(0, 20, 0, 28);
        offlineBox.addView(statusTxt);

        urlInput = new EditText(this);
        urlInput.setTextColor(Color.WHITE);
        urlInput.setHintTextColor(Color.parseColor("#64748B"));
        urlInput.setHint("http://192.168.237.105:8888");
        urlInput.setSingleLine(true);
        urlInput.setBackgroundColor(Color.parseColor("#161B26"));
        urlInput.setPadding(28, 22, 28, 22);
        SharedPreferences sp = getSharedPreferences(PREFS, MODE_PRIVATE);
        urlInput.setText(sp.getString(KEY_URL, "http://192.168.237.105:8888"));
        offlineBox.addView(urlInput);

        LinearLayout btnRow = new LinearLayout(this);
        btnRow.setOrientation(LinearLayout.HORIZONTAL);
        btnRow.setGravity(Gravity.CENTER);
        btnRow.setPadding(0, 24, 0, 0);

        Button connectBtn = new Button(this);
        connectBtn.setText("Kết nối URL này");
        connectBtn.setOnClickListener(v -> {
            String u = normalizeUrl(urlInput.getText().toString());
            if (!u.isEmpty()) {
                saveUrl(u);
                loadBrain(u);
            }
        });
        btnRow.addView(connectBtn);

        Button autoBtn = new Button(this);
        autoBtn.setText("Tự dò lại");
        autoBtn.setOnClickListener(v -> autoDiscoverAndLoad());
        btnRow.addView(autoBtn);

        offlineBox.addView(btnRow);

        root.addView(webView, new FrameLayout.LayoutParams(-1, -1));
        root.addView(offlineBox, new FrameLayout.LayoutParams(-1, -1));
        setContentView(root);

        autoDiscoverAndLoad();
    }

    private void showOffline(String msg) {
        runOnUiThread(() -> {
            webView.setVisibility(View.GONE);
            offlineBox.setVisibility(View.VISIBLE);
            statusTxt.setText(msg);
        });
    }

    private void loadBrain(String url) {
        activeUrl = url;
        runOnUiThread(() -> {
            offlineBox.setVisibility(View.GONE);
            webView.setVisibility(View.VISIBLE);
            webView.loadUrl(url);
        });
    }

    private void saveUrl(String url) {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(KEY_URL, url).apply();
    }

    private static String normalizeUrl(String raw) {
        String s = raw == null ? "" : raw.trim();
        if (s.isEmpty()) return "";
        if (!s.startsWith("http://") && !s.startsWith("https://")) {
            s = "http://" + s;
        }
        while (s.endsWith("/")) s = s.substring(0, s.length() - 1);
        return s;
    }

    private List<String> buildCandidates() {
        Set<String> out = new LinkedHashSet<>();
        String saved = normalizeUrl(getSharedPreferences(PREFS, MODE_PRIVATE).getString(KEY_URL, ""));
        if (!saved.isEmpty()) out.add(saved);

        String gw = getGatewayIp();
        if (!gw.isEmpty()) {
            out.add("http://" + gw + ":8888");
            out.add("http://" + gw + ":8890");
        }
        out.add("http://192.168.237.105:8888");
        out.add("http://192.168.57.214:8888");
        out.add("http://192.168.43.1:8888");
        return new ArrayList<>(out);
    }

    private String getGatewayIp() {
        try {
            ConnectivityManager cm = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm != null) {
                Network net = cm.getActiveNetwork();
                LinkProperties lp = net != null ? cm.getLinkProperties(net) : null;
                if (lp != null) {
                    for (RouteInfo r : lp.getRoutes()) {
                        InetAddress g = r.getGateway();
                        if (r.isDefaultRoute() && g instanceof Inet4Address) {
                            String ip = g.getHostAddress();
                            if (ip != null && !ip.equals("0.0.0.0")) return ip;
                        }
                    }
                }
            }
        } catch (Exception ignored) {}
        try {
            WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            if (wm != null && wm.getDhcpInfo() != null) {
                int gw = wm.getDhcpInfo().gateway;
                if (gw != 0) {
                    return (gw & 0xff) + "." + ((gw >> 8) & 0xff) + "." + ((gw >> 16) & 0xff) + "." + ((gw >> 24) & 0xff);
                }
            }
        } catch (Exception ignored) {}
        return "";
    }

    private void autoDiscoverAndLoad() {
        runOnUiThread(() -> {
            statusTxt.setText("Đang tự dò Mi 10S / PC Brain trên Wi-Fi...");
            offlineBox.setVisibility(View.VISIBLE);
        });
        new Thread(() -> {
            List<String> candidates = buildCandidates();
            for (String base : candidates) {
                if (probeBrain(base)) {
                    saveUrl(base);
                    runOnUiThread(() -> urlInput.setText(base));
                    loadBrain(base);
                    return;
                }
            }
            showOffline("Chưa tìm thấy Mi 10S / PC Brain. Hãy kiểm tra Wi-Fi hoặc nhập IP thủ công:");
        }).start();
    }

    private static boolean probeBrain(String base) {
        HttpURLConnection conn = null;
        try {
            URL u = new URL(base + "/api/sync_state");
            conn = (HttpURLConnection) u.openConnection();
            conn.setConnectTimeout(1200);
            conn.setReadTimeout(1200);
            conn.setRequestMethod("GET");
            return conn.getResponseCode() == 200;
        } catch (Exception e) {
            return false;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQ_FILE && fileCallback != null) {
            Uri[] res = WebChromeClient.FileChooserParams.parseResult(resultCode, data);
            fileCallback.onReceiveValue(res);
            fileCallback = null;
            return;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.getVisibility() == View.VISIBLE && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }
}
