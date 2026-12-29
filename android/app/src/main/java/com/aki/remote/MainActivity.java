package com.aki.remote;

import android.Manifest;
import android.annotation.SuppressLint;
import android.annotation.TargetApi;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Insets;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.View;
import android.view.Window;
import android.view.WindowInsets;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.webkit.PermissionRequest;
import android.webkit.SslErrorHandler;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.util.Collections;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * 아키 리모컨 — aki-agent v1.15.1 모바일 나전칠기 리모컨(web/)을 감싸는 Android WebView 앱.
 *
 * 보안 요약:
 *  - PC 주소는 AddressPolicy로 검증(Tailscale/루프백/사설 LAN http + 모든 https만 허용).
 *  - WebView는 JavaScript + DOM storage(localStorage 토큰)만 켜고 파일/콘텐츠 접근·혼합 콘텐츠·SSL 오류 무시를 모두 끈다.
 *  - addJavascriptInterface 브리지 없음. 하위 요청과 페이지 이동은 같은 출처(PC 리모컨 서버)만 허용.
 *  - 토큰/PIN은 앱 전용 SharedPreferences(MODE_PRIVATE, 백업 제외)에만 저장한다.
 */
public class MainActivity extends Activity {

    private static final String PREFS = "aki_remote";
    private static final String KEY_BASE_URL = "base_url";
    private static final String KEY_TOKEN = "token";
    private static final String KEY_SECRET_IS_PIN = "secret_is_pin";

    /** web/app.js가 읽는 localStorage 키와 동일해야 한다. */
    private static final String LS_TOKEN_KEY = "aki_remote_token_v1";

    private static final int REQ_AUDIO = 7001;
    private static final int MAX_TOKEN_INJECTION_RELOADS = 3;

    private SharedPreferences prefs;
    private FrameLayout root;
    private View connectView;
    private EditText addressInput;
    private EditText secretInput;
    private TextView toggleSecretBtn;
    private TextView connectStatus;
    private TextView connectError;
    private Button connectBtn;
    private ProgressBar connectProgress;
    private View webContainer;
    private WebView webView;
    private ProgressBar webProgress;
    private View floatingChip;
    private View errorView;
    private TextView errorMessage;

    private String baseUrl = "";
    private String token = "";
    private boolean secretVisible = false;
    private boolean editingSettings = false;
    private boolean webViewConfigured = false;
    private boolean pageLoadFailed = false;
    private boolean webPageLoaded = false;
    private int tokenInjectionReloads = 0;
    private PermissionRequest pendingAudioRequest;

    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private final Handler main = new Handler(Looper.getMainLooper());

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        root = findViewById(R.id.root);
        connectView = findViewById(R.id.connectView);
        addressInput = findViewById(R.id.addressInput);
        secretInput = findViewById(R.id.secretInput);
        toggleSecretBtn = findViewById(R.id.toggleSecretBtn);
        connectStatus = findViewById(R.id.connectStatus);
        connectError = findViewById(R.id.connectError);
        connectBtn = findViewById(R.id.connectBtn);
        connectProgress = findViewById(R.id.connectProgress);
        webContainer = findViewById(R.id.webContainer);
        webView = findViewById(R.id.webView);
        webProgress = findViewById(R.id.webProgress);
        floatingChip = findViewById(R.id.floatingChip);
        errorView = findViewById(R.id.errorView);
        errorMessage = findViewById(R.id.errorMessage);

        applySystemBarInsets();

        toggleSecretBtn.setOnClickListener(v -> toggleSecretVisibility());
        connectBtn.setOnClickListener(v -> attemptConnect());
        secretInput.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_DONE || actionId == EditorInfo.IME_ACTION_GO) {
                attemptConnect();
                return true;
            }
            return false;
        });

        findViewById(R.id.retryBtn).setOnClickListener(v -> retryLoad());
        findViewById(R.id.errorSettingsBtn).setOnClickListener(v -> showConnectView(true));
        findViewById(R.id.refreshChip).setOnClickListener(v -> retryLoad());
        findViewById(R.id.settingsChip).setOnClickListener(v -> showConnectView(true));

        String savedUrl = prefs.getString(KEY_BASE_URL, "");
        String savedToken = prefs.getString(KEY_TOKEN, "");
        if (!savedUrl.isEmpty() && !savedToken.isEmpty() && AddressPolicy.isAllowedUrl(savedUrl)) {
            showWebView(savedUrl, savedToken);
        } else {
            showConnectView(false);
        }
    }

    /** API 30+ edge-to-edge에서도 상태바·내비게이션바·키보드에 내용이 겹치지 않게 패딩으로 비워 둔다. */
    private void applySystemBarInsets() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            applyEdgeToEdgeInsets();
        }
        // API 26~29: 테마의 기본 fitsSystemWindows(장식 영역이 콘텐츠를 밀어냄)와 상태바/내비 바 색(@color/navy)으로 충분하다.
    }

    @TargetApi(Build.VERSION_CODES.R)
    private void applyEdgeToEdgeInsets() {
        Window window = getWindow();
        window.setDecorFitsSystemWindows(false);
        window.setStatusBarColor(Color.TRANSPARENT);
        window.setNavigationBarColor(Color.TRANSPARENT);
        window.setNavigationBarContrastEnforced(false);
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            Insets bars = insets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            return WindowInsets.CONSUMED;
        });
    }

    // ------------------------------------------------------------------
    // 1) 연결 · 설정 화면
    // ------------------------------------------------------------------

    private void showConnectView(boolean editing) {
        editingSettings = editing;
        hideKeyboard();
        if (webView != null && webViewConfigured) {
            webView.onPause();
            webView.pauseTimers();
        }
        errorView.setVisibility(View.GONE);
        webContainer.setVisibility(View.GONE);
        connectView.setVisibility(View.VISIBLE);
        addressInput.setText(baseUrl);
        secretInput.setText("");
        secretInput.setHint(token.isEmpty()
                ? R.string.hint_secret
                : R.string.hint_secret_saved);
        setConnectError(null);
        setConnectBusy(false);
    }

    /** v1.16.0: 설정 화면에서 뒤로 돌아올 때 페이지를 다시 불러오지 않고 기존 WebView(채팅 로그)를 이어 보여준다. */
    private void resumeWebView() {
        editingSettings = false;
        connectView.setVisibility(View.GONE);
        errorView.setVisibility(View.GONE);
        floatingChip.setVisibility(View.VISIBLE);
        webContainer.setVisibility(View.VISIBLE);
        webView.setVisibility(View.VISIBLE);
        webView.onResume();
        webView.resumeTimers();
    }

    private void toggleSecretVisibility() {
        secretVisible = !secretVisible;
        int start = secretInput.getSelectionEnd();
        if (secretVisible) {
            secretInput.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD);
            toggleSecretBtn.setText(R.string.btn_hide_secret);
        } else {
            secretInput.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
            toggleSecretBtn.setText(R.string.btn_show_secret);
        }
        secretInput.setSelection(Math.max(0, Math.min(start, secretInput.getText().length())));
    }

    private void attemptConnect() {
        setConnectError(null);
        String rawAddress = addressInput.getText().toString();
        String secret = secretInput.getText().toString().trim();

        final String norm;
        try {
            norm = AddressPolicy.normalizeBaseUrl(rawAddress);
        } catch (AddressPolicy.InvalidAddressException e) {
            setConnectError(e.getMessage());
            return;
        }

        final String savedUrl = prefs.getString(KEY_BASE_URL, "");
        final String savedToken = prefs.getString(KEY_TOKEN, "");
        final boolean reuseSaved = secret.isEmpty() && !savedToken.isEmpty() && norm.equals(savedUrl);
        if (secret.isEmpty() && !reuseSaved) {
            setConnectError(savedToken.isEmpty() || norm.equals(savedUrl)
                    ? "토큰 또는 페어링 PIN을 입력해 주세요."
                    : "주소를 바꾸면 토큰 또는 페어링 PIN을 다시 입력해 주세요.");
            return;
        }

        final boolean pinMode = !reuseSaved && secret.matches("\\d{4,12}");
        setConnectBusy(true);
        io.execute(() -> {
            try {
                final String finalToken;
                if (reuseSaved) {
                    RemoteApiClient.verifyToken(norm, savedToken);
                    finalToken = savedToken;
                } else if (pinMode) {
                    finalToken = RemoteApiClient.pairWithPin(norm, secret);
                } else {
                    RemoteApiClient.verifyToken(norm, secret);
                    finalToken = secret;
                }
                main.post(() -> {
                    if (isFinishing() || isDestroyed()) {
                        return;
                    }
                    setConnectBusy(false);
                    prefs.edit()
                            .putString(KEY_BASE_URL, norm)
                            .putString(KEY_TOKEN, finalToken)
                            .putBoolean(KEY_SECRET_IS_PIN, pinMode)
                            .apply();
                    secretInput.setText("");
                    showWebView(norm, finalToken);
                });
            } catch (RemoteApiClient.ApiException e) {
                main.post(() -> {
                    if (!isFinishing() && !isDestroyed()) {
                        setConnectBusy(false);
                        setConnectError(e.getMessage());
                    }
                });
            } catch (Exception e) {
                main.post(() -> {
                    if (!isFinishing() && !isDestroyed()) {
                        setConnectBusy(false);
                        setConnectError(RemoteApiClient.describeNetworkError(e));
                    }
                });
            }
        });
    }

    private void setConnectBusy(boolean busy) {
        connectBtn.setEnabled(!busy);
        connectBtn.setText(busy ? R.string.btn_connecting : R.string.btn_connect);
        connectProgress.setVisibility(busy ? View.VISIBLE : View.GONE);
        connectStatus.setVisibility(View.GONE);
        addressInput.setEnabled(!busy);
        secretInput.setEnabled(!busy);
        toggleSecretBtn.setEnabled(!busy);
    }

    private void setConnectError(String message) {
        if (message == null || message.isEmpty()) {
            connectError.setVisibility(View.GONE);
            connectError.setText("");
        } else {
            connectError.setText(message);
            connectError.setVisibility(View.VISIBLE);
        }
    }

    private void hideKeyboard() {
        try {
            InputMethodManager imm = (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
            View focused = getCurrentFocus();
            if (imm != null && focused != null) {
                imm.hideSoftInputFromWindow(focused.getWindowToken(), 0);
            }
        } catch (Exception ignored) {
        }
    }

    // ------------------------------------------------------------------
    // 2) WebView 리모컨 화면
    // ------------------------------------------------------------------

    @SuppressLint("SetJavaScriptEnabled")
    private void ensureWebViewConfigured() {
        if (webViewConfigured) {
            return;
        }
        WebSettings s = webView.getSettings();
        s.setJavaScriptEnabled(true);            // 리모컨 웹 UI 동작에 필수
        s.setDomStorageEnabled(true);            // localStorage(aki_remote_token_v1) 저장에 필수
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setAllowFileAccessFromFileURLs(false);
        s.setAllowUniversalAccessFromFileURLs(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setJavaScriptCanOpenWindowsAutomatically(false);
        s.setSupportMultipleWindows(false);
        s.setGeolocationEnabled(false);
        s.setSaveFormData(false);
        s.setMediaPlaybackRequiresUserGesture(false); // 응답 오디오 재생 허용
        s.setCacheMode(WebSettings.LOAD_DEFAULT);
        // v1.16.0: 웹 UI가 APK 안임을 감지해 우하단 플로팅 칩과 겹치지 않는 안전 여백을 적용할 수 있게 UA 표식을 붙인다.
        String ua = s.getUserAgentString();
        if (ua != null && !ua.contains("AkiRemoteAndroid")) {
            s.setUserAgentString(ua + " AkiRemoteAndroid/1.16");
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            s.setSafeBrowsingEnabled(true);
        }
        webView.setBackgroundColor(getColor(R.color.navy));
        webView.setVerticalScrollBarEnabled(false);
        webView.setHorizontalScrollBarEnabled(false);
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);
        webView.setWebViewClient(new AkiWebViewClient());
        webView.setWebChromeClient(new AkiChromeClient());
        webViewConfigured = true;
    }

    private void showWebView(String url, String tok) {
        baseUrl = url;
        token = tok;
        pageLoadFailed = false;
        webPageLoaded = false;
        tokenInjectionReloads = MAX_TOKEN_INJECTION_RELOADS;
        ensureWebViewConfigured();
        connectView.setVisibility(View.GONE);
        errorView.setVisibility(View.GONE);
        floatingChip.setVisibility(View.VISIBLE);
        webContainer.setVisibility(View.VISIBLE);
        webView.onResume();
        webView.resumeTimers();
        webView.setVisibility(View.VISIBLE);
        webProgress.setVisibility(View.VISIBLE);
        webView.loadUrl(url);
    }

    private void retryLoad() {
        if (baseUrl.isEmpty()) {
            showConnectView(false);
            return;
        }
        pageLoadFailed = false;
        webPageLoaded = false;
        tokenInjectionReloads = MAX_TOKEN_INJECTION_RELOADS;
        errorView.setVisibility(View.GONE);
        webView.setVisibility(View.VISIBLE);
        webProgress.setVisibility(View.VISIBLE);
        webView.loadUrl(baseUrl);
    }

    private void showLoadError(String message) {
        pageLoadFailed = true;
        webProgress.setVisibility(View.GONE);
        errorMessage.setText(message);
        errorView.setVisibility(View.VISIBLE);
    }

    private static String unquoteJsString(String jsonValue) {
        if (jsonValue == null || jsonValue.equals("null")) {
            return "";
        }
        String v = jsonValue;
        if (v.length() >= 2 && v.startsWith("\"") && v.endsWith("\"")) {
            v = v.substring(1, v.length() - 1);
        }
        return v;
    }

    /**
     * 웹 UI는 페이지 로드 직후 localStorage의 토큰을 읽는다.
     * onPageFinished 시점에는 이미 스크립트가 실행됐으므로, 다르면 저장한 뒤 한 번 새로고침해
     * 토큰이 들어간 상태로 페이지가 시작되게 한다.
     */
    private void injectTokenThenFinish() {
        if (token.isEmpty()) {
            finishPageLoad();
            return;
        }
        String checkJs = "(function(){try{return String(localStorage.getItem("
                + JSONObject.quote(LS_TOKEN_KEY) + ")||'');}catch(e){return '';}})()";
        webView.evaluateJavascript(checkJs, value -> {
            String current = unquoteJsString(value);
            if (token.equals(current)) {
                tokenInjectionReloads = 0;
                finishPageLoad();
                return;
            }
            // v1.16.0: 웹 localStorage에 다른 토큰이 이미 있으면(예: 웹 인증 카드에서 PIN 페어링으로 새 세션 토큰 발급)
            // 옛 prefs 토큰으로 덮어쓰지 말고, 현재 웹 토큰이 유효하면 prefs를 그쪽으로 동기화해 재실행 시 401 재발을 막는다.
            if (!current.isEmpty()) {
                final String webToken = current;
                io.execute(() -> {
                    boolean valid = false;
                    try {
                        RemoteApiClient.verifyToken(baseUrl, webToken);
                        valid = true;
                    } catch (Exception ignored) {
                        valid = false;
                    }
                    final boolean keepWebToken = valid;
                    main.post(() -> {
                        if (isFinishing() || isDestroyed()) {
                            return;
                        }
                        if (keepWebToken) {
                            token = webToken;
                            prefs.edit().putString(KEY_TOKEN, webToken).apply();
                            tokenInjectionReloads = 0;
                            finishPageLoad();
                        } else if (tokenInjectionReloads > 0) {
                            tokenInjectionReloads--;
                            webView.evaluateJavascript(setTokenJs(), result -> webView.reload());
                        } else {
                            finishPageLoad();
                        }
                    });
                });
                return;
            }
            if (tokenInjectionReloads <= 0) {
                webView.evaluateJavascript(setTokenJs(), null);
                finishPageLoad();
                return;
            }
            webView.evaluateJavascript(setTokenJs(), result -> {
                tokenInjectionReloads--;
                if (tokenInjectionReloads >= 0) {
                    webView.reload();
                } else {
                    finishPageLoad();
                }
            });
        });
    }

    private String setTokenJs() {
        return "(function(){try{localStorage.setItem(" + JSONObject.quote(LS_TOKEN_KEY) + ","
                + JSONObject.quote(token) + ");return 'ok';}catch(e){return 'err';}})()";
    }

    private void finishPageLoad() {
        webProgress.setVisibility(View.GONE);
        webPageLoaded = true;
    }

    private String describeWebViewError(WebResourceError error) {
        if (error == null) {
            return "페이지를 불러오지 못했어요. 다시 시도해 주세요.";
        }
        int code = error.getErrorCode();
        switch (code) {
            case WebViewClient.ERROR_HOST_LOOKUP:
                return "PC 주소를 찾을 수 없어요.\n같은 Wi-Fi 또는 Tailscale 연결인지, 주소가 맞는지 확인해 주세요.";
            case WebViewClient.ERROR_CONNECT:
                return "PC에 연결할 수 없어요.\nPC에서 아키 리모컨 서버(remote_api)가 켜져 있는지 확인해 주세요.";
            case WebViewClient.ERROR_TIMEOUT:
                return "PC 응답이 없어요(시간 초과).\n잠시 뒤 다시 시도해 주세요.";
            case WebViewClient.ERROR_FAILED_SSL_HANDSHAKE:
                return "HTTPS 보안 연결에 실패했어요.\n인증서가 유효한 주소인지 확인해 주세요.";
            default:
                String desc = String.valueOf(error.getDescription());
                return "페이지를 불러오지 못했어요 (" + desc + ").\n다시 시도하거나 설정에서 주소를 확인해 주세요.";
        }
    }

    private static WebResourceResponse blockedResponse() {
        return new WebResourceResponse(
                "text/plain",
                "utf-8",
                403,
                "Forbidden",
                Collections.singletonMap("Cache-Control", "no-store"),
                new ByteArrayInputStream(new byte[0]));
    }

    private class AkiWebViewClient extends WebViewClient {

        @Override
        public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
            super.onPageStarted(view, url, favicon);
            if (!pageLoadFailed && errorView.getVisibility() != View.VISIBLE) {
                webProgress.setVisibility(View.VISIBLE);
            }
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            super.onPageFinished(view, url);
            if (pageLoadFailed) {
                return;
            }
            if (url != null && AddressPolicy.isSameOrigin(url, baseUrl)) {
                injectTokenThenFinish();
            } else {
                finishPageLoad();
            }
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri uri = request.getUrl();
            if (uri == null) {
                return true;
            }
            String u = uri.toString();
            String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
            if (scheme.equals("about") || scheme.equals("javascript")) {
                return false;
            }
            // 같은 출처(PC 리모컨 서버) 안에서만 이동 허용. 외부 사이트·다른 호스트는 차단.
            return !AddressPolicy.isSameOrigin(u, baseUrl);
        }

        @Override
        public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            Uri uri = request.getUrl();
            if (uri == null) {
                return null;
            }
            String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
            if (!scheme.equals("http") && !scheme.equals("https")) {
                return null;
            }
            String u = uri.toString();
            if (!AddressPolicy.isAllowedUrl(u) || !AddressPolicy.isSameOrigin(u, baseUrl)) {
                return blockedResponse();
            }
            return null;
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
            super.onReceivedError(view, request, error);
            if (request != null && request.isForMainFrame()) {
                showLoadError(describeWebViewError(error));
            }
        }

        @Override
        public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse errorResponse) {
            super.onReceivedHttpError(view, request, errorResponse);
            if (request == null || !request.isForMainFrame() || errorResponse == null) {
                return;
            }
            int code = errorResponse.getStatusCode();
            if (code < 400) {
                return;
            }
            if (code == 403) {
                showLoadError("PC 리모컨 서버가 이 주소의 접속을 거부했어요 (403).\n"
                        + "Tailscale 주소(http://100.x.y.z:8765)인지, PC의 remote_api 설정(allow_tailscale / allow_lan)을 확인해 주세요.");
            } else if (code == 404) {
                showLoadError("PC에서 아키 리모컨 웹 UI를 찾지 못했어요 (404).\nPC의 aki-agent가 v1.15.0 이상인지 확인해 주세요.");
            } else {
                showLoadError("PC 리모컨 서버 오류가 났어요 (HTTP " + code + ").\n잠시 뒤 다시 시도해 주세요.");
            }
        }

        @Override
        public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
            // SSL 오류는 절대 무시(proceed)하지 않는다.
            handler.cancel();
            showLoadError("HTTPS 인증서를 확인할 수 없어 연결을 막았어요.\n인증서가 유효한 https:// 주소를 사용해 주세요.");
        }
    }

    private class AkiChromeClient extends WebChromeClient {
        @Override
        public void onPermissionRequest(PermissionRequest request) {
            if (request == null) {
                return;
            }
            try {
                String origin = request.getOrigin() == null ? "" : request.getOrigin().toString();
                String[] resources = request.getResources();
                boolean audioOnly = resources != null && resources.length > 0;
                if (resources != null) {
                    for (String r : resources) {
                        if (!PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(r)) {
                            audioOnly = false;
                            break;
                        }
                    }
                }
                // 마이크(AUDIO_CAPTURE)만, 같은 출처(우리 PC 리모컨 서버)에만 허용
                if (!audioOnly || !AddressPolicy.isSameOrigin(origin, baseUrl)) {
                    request.deny();
                    return;
                }
                if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                    request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                } else {
                    if (pendingAudioRequest != null) {
                        try {
                            pendingAudioRequest.deny();
                        } catch (Exception ignored) {
                        }
                    }
                    pendingAudioRequest = request;
                    requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_AUDIO);
                }
            } catch (Exception e) {
                try {
                    request.deny();
                } catch (Exception ignored) {
                }
            }
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != REQ_AUDIO || pendingAudioRequest == null) {
            return;
        }
        PermissionRequest req = pendingAudioRequest;
        pendingAudioRequest = null;
        try {
            if (grantResults.length > 0 && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
                req.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
            } else {
                req.deny();
                Toast.makeText(this, "마이크 권한이 없어 음성 입력을 쓸 수 없어요. 텍스트 입력은 그대로 됩니다.", Toast.LENGTH_LONG).show();
            }
        } catch (Exception ignored) {
        }
    }

    // ------------------------------------------------------------------
    // 3) 생명주기 · 뒤로가기
    // ------------------------------------------------------------------

    @Override
    protected void onPause() {
        super.onPause();
        if (webView != null && webViewConfigured) {
            webView.onPause();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (webView != null && webViewConfigured && webContainer.getVisibility() == View.VISIBLE) {
            webView.onResume();
        }
    }

    @Override
    protected void onDestroy() {
        try {
            io.shutdownNow();
        } catch (Exception ignored) {
        }
        if (pendingAudioRequest != null) {
            try {
                pendingAudioRequest.deny();
            } catch (Exception ignored) {
            }
            pendingAudioRequest = null;
        }
        if (webView != null) {
            try {
                webView.stopLoading();
                webView.loadUrl("about:blank");
                webView.destroy();
            } catch (Exception ignored) {
            }
            webView = null;
        }
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        if (connectView.getVisibility() == View.VISIBLE) {
            if (editingSettings && !baseUrl.isEmpty() && !token.isEmpty()) {
                // v1.16.0: 설정 화면에서 돌아올 때 재로드하지 않고 기존 웹 화면(채팅 로그 유지)으로 복귀한다.
                if (webViewConfigured && webPageLoaded) {
                    resumeWebView();
                } else {
                    showWebView(baseUrl, token);
                }
            } else {
                finish();
            }
            return;
        }
        if (errorView.getVisibility() == View.VISIBLE) {
            confirmExit();
            return;
        }
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        confirmExit();
    }

    private void confirmExit() {
        new AlertDialog.Builder(this)
                .setTitle(R.string.exit_title)
                .setPositiveButton(R.string.btn_exit, (dialog, which) -> finish())
                .setNegativeButton(R.string.btn_cancel, null)
                .show();
    }
}
