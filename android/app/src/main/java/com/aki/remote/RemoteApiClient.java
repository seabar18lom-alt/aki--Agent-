package com.aki.remote;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.ConnectException;
import java.net.HttpURLConnection;
import java.net.NoRouteToHostException;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.UnknownHostException;
import java.nio.charset.StandardCharsets;

/**
 * PC의 아키 리모컨 서버(aki_agent/remote_api.py)와 연결 확인·PIN 페어링만 담당하는 최소 HTTP 클라이언트.
 * - 토큰/PIN은 어디에도 기록(로그)하지 않는다.
 * - 리다이렉트를 따라가지 않는다(허용 출처 밖으로 토큰이 새는 것 방지).
 */
final class RemoteApiClient {

    private static final int CONNECT_TIMEOUT_MS = 6000;
    private static final int READ_TIMEOUT_MS = 9000;

    static final class ApiException extends Exception {
        final int statusCode;

        ApiException(int statusCode, String message) {
            super(message);
            this.statusCode = statusCode;
        }
    }

    private RemoteApiClient() {
    }

    /** 4~12자리 숫자 PIN → POST /api/pair 로 24시간 세션 토큰을 발급받는다. */
    static String pairWithPin(String baseUrl, String pin) throws IOException, ApiException {
        HttpURLConnection conn = open(baseUrl + "/api/pair", "POST");
        byte[] body = ("{\"pin\":" + JSONObject.quote(pin) + "}").getBytes(StandardCharsets.UTF_8);
        conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        conn.setFixedLengthStreamingMode(body.length);
        try (OutputStream os = conn.getOutputStream()) {
            os.write(body);
        }
        int code = conn.getResponseCode();
        String text = readBody(conn, code);
        conn.disconnect();
        if (code == 200) {
            try {
                String tok = new JSONObject(text).optString("token", "").trim();
                if (!tok.isEmpty()) {
                    return tok;
                }
            } catch (Exception ignored) {
            }
            throw new ApiException(200, "PC 응답에 세션 토큰이 없습니다. PC의 aki-agent(v1.15.0 이상)인지 확인해 주세요.");
        }
        throw new ApiException(code, mapServerError(code, extractError(text)));
    }

    /** Bearer 토큰으로 GET /api/status 를 호출해 토큰·주소가 유효한지 확인한다. */
    static void verifyToken(String baseUrl, String token) throws IOException, ApiException {
        HttpURLConnection conn = open(baseUrl + "/api/status", "GET");
        conn.setRequestProperty("Authorization", "Bearer " + token);
        conn.setRequestProperty("X-Aki-Token", token);
        int code = conn.getResponseCode();
        String text = readBody(conn, code);
        conn.disconnect();
        if (code == 200) {
            return;
        }
        throw new ApiException(code, mapServerError(code, extractError(text)));
    }

    private static HttpURLConnection open(String url, String method) throws IOException {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        conn.setRequestMethod(method);
        conn.setConnectTimeout(CONNECT_TIMEOUT_MS);
        conn.setReadTimeout(READ_TIMEOUT_MS);
        conn.setUseCaches(false);
        conn.setInstanceFollowRedirects(false);
        conn.setRequestProperty("Accept", "application/json");
        conn.setRequestProperty("User-Agent", "AkiRemoteAndroid/1.0");
        return conn;
    }

    private static String readBody(HttpURLConnection conn, int code) {
        try (InputStream in = code >= 400 ? conn.getErrorStream() : conn.getInputStream()) {
            if (in == null) {
                return "";
            }
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            int total = 0;
            while ((n = in.read(buf)) != -1) {
                total += n;
                if (total > 65536) {
                    break;
                }
                bos.write(buf, 0, n);
            }
            return bos.toString("UTF-8");
        } catch (Exception e) {
            return "";
        }
    }

    private static String extractError(String text) {
        if (text == null || text.isEmpty()) {
            return "";
        }
        try {
            return new JSONObject(text).optString("error", "").trim();
        } catch (Exception e) {
            return "";
        }
    }

    private static String mapServerError(int code, String serverMessage) {
        if (code == 401) {
            String base = serverMessage.isEmpty()
                    ? "인증에 실패했어요 (401). 토큰 또는 PIN을 확인해 주세요."
                    : serverMessage + " (401)";
            return base + "\nPIN은 1분에 5번까지만 시도할 수 있어요.";
        }
        if (code == 403) {
            String base = serverMessage.isEmpty()
                    ? "PC 리모컨 서버가 이 주소의 접속을 거부했어요 (403)."
                    : serverMessage + " (403)";
            return base + "\nTailscale 주소(http://100.x.y.z:8765)인지, PC의 remote_api 설정(allow_tailscale / allow_lan)을 확인해 주세요.";
        }
        if (code == 429) {
            return serverMessage.isEmpty() ? "시도가 너무 많아요. 1분 뒤 다시 시도해 주세요. (429)" : serverMessage + " (429)";
        }
        if (code == 404) {
            return "PC 리모컨 서버를 찾지 못했어요 (404). PC에서 아키 리모컨 서버(remote_api)가 켜져 있는지 확인해 주세요.";
        }
        if (code >= 500) {
            return "PC 리모컨 서버 오류가 났어요 (" + code + ")." + (serverMessage.isEmpty() ? "" : " " + serverMessage);
        }
        return serverMessage.isEmpty() ? "연결에 실패했어요 (HTTP " + code + ")." : serverMessage + " (" + code + ")";
    }

    static String describeNetworkError(Exception e) {
        if (e instanceof UnknownHostException) {
            return "PC 주소를 찾을 수 없어요.\n주소가 맞는지, 같은 Wi-Fi 또는 Tailscale에 연결돼 있는지 확인해 주세요.";
        }
        if (e instanceof SocketTimeoutException) {
            return "PC 응답이 없어요(시간 초과).\nPC가 켜져 있고 같은 Wi-Fi/Tailscale인지 확인한 뒤 다시 시도해 주세요.";
        }
        if (e instanceof ConnectException || e instanceof NoRouteToHostException) {
            return "PC에 연결할 수 없어요.\nPC에서 아키 리모컨 서버(remote_api)가 켜져 있는지, 주소·포트(기본 8765)가 맞는지 확인해 주세요.";
        }
        if (e instanceof javax.net.ssl.SSLException) {
            return "HTTPS 보안 연결에 실패했어요.\n인증서가 유효한 주소인지 확인해 주세요.";
        }
        String m = e.getMessage();
        return "연결하지 못했어요" + (m == null || m.isEmpty() ? "." : ": " + m) + "\n주소와 PC 서버 상태를 확인해 주세요.";
    }
}
