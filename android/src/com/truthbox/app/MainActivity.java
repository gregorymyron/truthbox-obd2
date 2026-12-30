package com.truthbox.app;

import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.SpannableString;
import android.text.Spanned;
import android.text.style.ForegroundColorSpan;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Dedicated full-screen Android kiosk shell for the Truth Box OBD-II appliance.
 *
 * - Pure dark AMOLED chrome (no browser URL bar, no tabs, screen stays awake).
 * - Silently auto-starts the local Python/Flask Truth Box backend via Termux's
 *   background RUN_COMMAND service if 127.0.0.1:8080 is not already listening.
 * - Double-tap Back protection so the user never exits mid-inspection.
 */
public class MainActivity extends Activity {

    private static final String BASE_URL = "http://127.0.0.1:8080";
    private static final String HEALTH_URL = BASE_URL + "/api/status";
    private static final String TERMUX_PKG = "com.termux";
    private static final String TERMUX_SERVICE = "com.termux.app.RunCommandService";
    private static final String TERMUX_ACTION = "com.termux.RUN_COMMAND";
    private static final String TERMUX_PERM = "com.termux.permission.RUN_COMMAND";
    private static final String START_SCRIPT = "/data/data/com.termux/files/home/truthbox/termux/start_truthbox.sh";
    private static final String WORKDIR = "/data/data/com.termux/files/home/truthbox";
    private static final int REQ_TERMUX_PERM = 101;

    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private WebView webView;
    private LinearLayout splashView;
    private ProgressBar spinner;
    private TextView statusText;
    private LinearLayout errorButtons;

    private volatile boolean backendBooting = false;
    private volatile boolean pageLoaded = false;
    private long lastBackPressMs = 0L;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        Window win = getWindow();
        win.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        win.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
        win.setStatusBarColor(Color.BLACK);
        win.setNavigationBarColor(Color.BLACK);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);

        webView = buildWebView();
        webView.setVisibility(View.INVISIBLE);
        root.addView(webView, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));

        splashView = buildSplashView();
        root.addView(splashView, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));

        setContentView(root);
        ensureBackendAndLoad();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (pageLoaded && !backendBooting) {
            // Silently verify backend survived if Android reclaimed Termux while away.
            new Thread(() -> {
                if (!isBackendAlive()) {
                    mainHandler.post(() -> {
                        pageLoaded = false;
                        showSplash("Reconnecting to Truth Box engine...", true, false);
                        ensureBackendAndLoad();
                    });
                }
            }).start();
        }
    }

    private WebView buildWebView() {
        WebView wv = new WebView(this);
        wv.setBackgroundColor(Color.BLACK);
        WebSettings s = wv.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setCacheMode(WebSettings.LOAD_NO_CACHE);
        s.setBuiltInZoomControls(false);
        s.setDisplayZoomControls(false);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);

        wv.setWebChromeClient(new WebChromeClient());
        wv.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                super.onPageFinished(view, url);
                if (url != null && url.startsWith(BASE_URL)) {
                    pageLoaded = true;
                    webView.setVisibility(View.VISIBLE);
                    splashView.setVisibility(View.GONE);
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError err) {
                super.onReceivedError(view, req, err);
                if (req != null && req.isForMainFrame()) {
                    pageLoaded = false;
                    showSplash("Engine disconnected. Tap Retry to restart.", false, true);
                }
            }
        });
        return wv;
    }

    private LinearLayout buildSplashView() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setBackgroundColor(Color.BLACK);
        int pad = dp(28);
        box.setPadding(pad, pad, pad, pad);

        TextView title = new TextView(this);
        SpannableString sp = new SpannableString("TRUTHBOX");
        sp.setSpan(new ForegroundColorSpan(Color.WHITE), 0, 5, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        sp.setSpan(new ForegroundColorSpan(0xFF38BDF8), 5, 8, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        title.setText(sp);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 38);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setLetterSpacing(0.12f);
        title.setGravity(Gravity.CENTER);
        box.addView(title);

        TextView sub = new TextView(this);
        sub.setText("OBD-II PRE-PURCHASE APPLIANCE");
        sub.setTextColor(0xFF8396B0);
        sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        sub.setTypeface(Typeface.DEFAULT_BOLD);
        sub.setLetterSpacing(0.15f);
        sub.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams subLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        subLp.topMargin = dp(6);
        subLp.bottomMargin = dp(32);
        box.addView(sub, subLp);

        spinner = new ProgressBar(this);
        spinner.setIndeterminate(true);
        box.addView(spinner);

        statusText = new TextView(this);
        statusText.setText("Connecting to diagnostic engine...");
        statusText.setTextColor(0xFFCBD5E1);
        statusText.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        statusText.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams stLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        stLp.topMargin = dp(18);
        box.addView(statusText, stLp);

        errorButtons = new LinearLayout(this);
        errorButtons.setOrientation(LinearLayout.VERTICAL);
        errorButtons.setGravity(Gravity.CENTER);
        errorButtons.setVisibility(View.GONE);
        LinearLayout.LayoutParams ebLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        ebLp.topMargin = dp(24);

        Button retryBtn = makeActionButton("RETRY ENGINE START", 0xFF0284C7);
        retryBtn.setOnClickListener(v -> ensureBackendAndLoad());
        errorButtons.addView(retryBtn);

        Button termuxBtn = makeActionButton("OPEN TERMUX", 0xFF1E293B);
        LinearLayout.LayoutParams tbLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(52));
        tbLp.topMargin = dp(12);
        termuxBtn.setLayoutParams(tbLp);
        termuxBtn.setOnClickListener(v -> {
            Intent launch = getPackageManager().getLaunchIntentForPackage(TERMUX_PKG);
            if (launch != null) {
                startActivity(launch);
            } else {
                Toast.makeText(this, "Termux not installed", Toast.LENGTH_SHORT).show();
            }
        });
        errorButtons.addView(termuxBtn);

        box.addView(errorButtons, ebLp);
        return box;
    }

    private Button makeActionButton(String label, int bgColor) {
        Button b = new Button(this);
        b.setText(label);
        b.setTextColor(Color.WHITE);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setBackgroundColor(bgColor);
        b.setLayoutParams(new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(54)));
        return b;
    }

    private void showSplash(String msg, boolean showSpinner, boolean showButtons) {
        splashView.setVisibility(View.VISIBLE);
        webView.setVisibility(View.INVISIBLE);
        statusText.setText(msg);
        spinner.setVisibility(showSpinner ? View.VISIBLE : View.GONE);
        errorButtons.setVisibility(showButtons ? View.VISIBLE : View.GONE);
    }

    private void ensureBackendAndLoad() {
        if (backendBooting) return;
        backendBooting = true;
        showSplash("Connecting to diagnostic engine...", true, false);

        new Thread(() -> {
            if (isBackendAlive()) {
                backendBooting = false;
                mainHandler.post(() -> webView.loadUrl(BASE_URL));
                return;
            }

            mainHandler.post(() -> statusText.setText("Starting Truth Box engine..."));
            boolean launched = triggerTermuxBackend();
            if (!launched) {
                backendBooting = false;
                return;
            }

            long deadline = System.currentTimeMillis() + 15000L;
            while (System.currentTimeMillis() < deadline) {
                try {
                    Thread.sleep(300L);
                } catch (InterruptedException ignored) {
                    break;
                }
                if (isBackendAlive()) {
                    backendBooting = false;
                    mainHandler.post(() -> webView.loadUrl(BASE_URL));
                    return;
                }
            }

            backendBooting = false;
            mainHandler.post(() -> showSplash(
                    "Engine did not respond on 127.0.0.1:8080.\nTap Retry or check Termux.",
                    false, true));
        }).start();
    }

    private boolean triggerTermuxBackend() {
        if (Build.VERSION.SDK_INT >= 23
                && checkSelfPermission(TERMUX_PERM) != PackageManager.PERMISSION_GRANTED) {
            mainHandler.post(() -> requestPermissions(new String[]{TERMUX_PERM}, REQ_TERMUX_PERM));
            return false;
        }

        Intent intent = new Intent();
        intent.setClassName(TERMUX_PKG, TERMUX_SERVICE);
        intent.setAction(TERMUX_ACTION);
        intent.putExtra("com.termux.RUN_COMMAND_PATH", START_SCRIPT);
        intent.putExtra("com.termux.RUN_COMMAND_ARGUMENTS", new String[]{"serve", "--no-open"});
        intent.putExtra("com.termux.RUN_COMMAND_WORKDIR", WORKDIR);
        intent.putExtra("com.termux.RUN_COMMAND_BACKGROUND", true);

        try {
            if (Build.VERSION.SDK_INT >= 26) {
                startForegroundService(intent);
            } else {
                startService(intent);
            }
            return true;
        } catch (Exception ex) {
            mainHandler.post(() -> showSplash(
                    "Could not auto-start Termux service:\n" + ex.getMessage(),
                    false, true));
            return false;
        }
    }

    @Override
    public void onRequestPermissionsResult(int reqCode, String[] perms, int[] results) {
        super.onRequestPermissionsResult(reqCode, perms, results);
        if (reqCode == REQ_TERMUX_PERM) {
            if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) {
                ensureBackendAndLoad();
            } else {
                showSplash("Termux RUN_COMMAND permission denied.\nTap Retry to allow.", false, true);
            }
        }
    }

    private boolean isBackendAlive() {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(HEALTH_URL).openConnection();
            conn.setConnectTimeout(450);
            conn.setReadTimeout(450);
            conn.setRequestMethod("GET");
            return conn.getResponseCode() == 200;
        } catch (Exception ignored) {
            return false;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.getVisibility() == View.VISIBLE && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        long now = System.currentTimeMillis();
        if (now - lastBackPressMs < 2000L) {
            super.onBackPressed();
        } else {
            lastBackPressMs = now;
            Toast.makeText(this, "Press Back again to exit Truth Box", Toast.LENGTH_SHORT).show();
        }
    }

    private int dp(int value) {
        return Math.round(TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP, value, getResources().getDisplayMetrics()));
    }
}
