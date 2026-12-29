package com.aki.remote;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.Locale;

/**
 * 아키 리모컨 주소 허용 정책 (Android 의존성 없는 순수 Java — 단위 테스트 대상).
 *
 * 허용 범위:
 *   - https:// : 모든 호스트 (시스템 CA만 신뢰, SSL 오류는 절대 무시하지 않음)
 *   - http://  : Tailscale IPv4 100.64.0.0/10, Tailscale IPv6 fd7a:115c:a1e0::/48, *.ts.net,
 *                루프백(localhost, 127.0.0.0/8, ::1),
 *                사설 LAN(10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, fc00::/7, fe80::/10)
 *   - 차단   : 공인 IP·외부 도메인의 http://, 0.0.0.0, 사용자정보(@) 포함 주소, http/https 외 스킴
 *
 * network_security_config.xml은 CIDR 지정을 지원하지 않으므로 평문 허용은 XML에서 켜되,
 * 실제 주소 허용 판정은 이 클래스가 전담한다(WebView 진입·하위 요청·팝업 이동 모두 검사).
 */
public final class AddressPolicy {

    public static final class InvalidAddressException extends Exception {
        public InvalidAddressException(String message) {
            super(message);
        }
    }

    static final String HTTP_HOST_ERROR =
            "HTTP 주소는 Tailscale(100.64–100.127.x.x) · 같은 Wi-Fi 사설 IP(192.168.x.x 등) · localhost만 허용됩니다.\n"
                    + "외부 서버는 https:// 로 입력해 주세요.";

    private AddressPolicy() {
    }

    /** 입력한 주소를 정규화(http:// 보정, 대소문자/경로 정리)하고 허용 범위인지 검증한다. */
    public static String normalizeBaseUrl(String raw) throws InvalidAddressException {
        if (raw == null) {
            throw new InvalidAddressException("PC 주소를 입력해 주세요.");
        }
        String s = raw.trim();
        if (s.isEmpty()) {
            throw new InvalidAddressException("PC 주소를 입력해 주세요.");
        }
        if (s.length() > 300) {
            throw new InvalidAddressException("주소가 너무 깁니다.");
        }
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c <= 0x20 || c == 0x7f) {
                throw new InvalidAddressException("주소에 공백이나 제어 문자를 넣을 수 없습니다.");
            }
        }
        if (!s.contains("://")) {
            s = "http://" + s;
        }
        URI uri;
        try {
            uri = new URI(s);
        } catch (URISyntaxException e) {
            throw new InvalidAddressException("주소 형식이 올바르지 않습니다. 예: http://100.x.y.z:8765");
        }
        String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
        if (!scheme.equals("http") && !scheme.equals("https")) {
            throw new InvalidAddressException("http:// 또는 https:// 주소만 허용합니다.");
        }
        String rawAuthority = uri.getRawAuthority();
        if (uri.getRawUserInfo() != null || (rawAuthority != null && rawAuthority.contains("@"))) {
            throw new InvalidAddressException("주소에 아이디·비밀번호(@)를 넣을 수 없습니다.");
        }
        String host = uri.getHost();
        if (host == null || host.isEmpty()) {
            throw new InvalidAddressException("주소에서 호스트를 읽을 수 없습니다. 예: http://100.x.y.z:8765");
        }
        String normHost = normalizeHost(host);
        int port = uri.getPort();
        if (port == 0 || port > 65535) {
            throw new InvalidAddressException("포트 번호가 올바르지 않습니다.");
        }
        if (scheme.equals("http")) {
            if (!isAllowedPlainHttpHost(normHost)) {
                throw new InvalidAddressException(HTTP_HOST_ERROR);
            }
        } else if (!isAllowedHttpsHost(normHost)) {
            throw new InvalidAddressException("허용되지 않는 HTTPS 주소입니다.");
        }
        String path = uri.getRawPath() == null ? "" : uri.getRawPath();
        if (path.equals("/")) {
            path = "";
        }
        StringBuilder sb = new StringBuilder();
        sb.append(scheme).append("://");
        if (normHost.contains(":")) {
            sb.append('[').append(normHost).append(']');
        } else {
            sb.append(normHost);
        }
        if (port != -1) {
            sb.append(':').append(port);
        }
        sb.append(path);
        return sb.toString();
    }

    /** 네트워크 요청(WebView 하위 요청 포함) URL이 허용 범위인지 검사한다. */
    public static boolean isAllowedUrl(String url) {
        if (url == null || url.isEmpty()) {
            return false;
        }
        URI uri;
        try {
            uri = new URI(url);
        } catch (Exception e) {
            return false;
        }
        String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
        if (!scheme.equals("http") && !scheme.equals("https")) {
            return false;
        }
        if (uri.getRawUserInfo() != null) {
            return false;
        }
        String host = uri.getHost();
        if (host == null || host.isEmpty()) {
            return false;
        }
        String normHost = normalizeHost(host);
        if (scheme.equals("https")) {
            return isAllowedHttpsHost(normHost);
        }
        return isAllowedPlainHttpHost(normHost);
    }

    /** 두 URL이 같은 출처(scheme + host + 실효 포트)인지 검사한다. */
    public static boolean isSameOrigin(String url, String baseUrl) {
        if (url == null || baseUrl == null) {
            return false;
        }
        try {
            URI u = new URI(url);
            URI base = new URI(baseUrl);
            if (u.getScheme() == null || base.getScheme() == null) {
                return false;
            }
            if (!u.getScheme().equalsIgnoreCase(base.getScheme())) {
                return false;
            }
            String uh = u.getHost() == null ? "" : normalizeHost(u.getHost());
            String bh = base.getHost() == null ? "" : normalizeHost(base.getHost());
            if (uh.isEmpty() || !uh.equals(bh)) {
                return false;
            }
            return effectivePort(u) == effectivePort(base);
        } catch (Exception e) {
            return false;
        }
    }

    /** http:// 평문으로 허용되는 호스트인지 검사한다(사설·루프백·Tailscale만). */
    public static boolean isAllowedPlainHttpHost(String host) {
        String h = normalizeHost(host == null ? "" : host);
        if (h.isEmpty()) {
            return false;
        }
        if (h.equals("localhost")) {
            return true;
        }
        int[] v4 = parseIpv4(h);
        if (v4 != null) {
            if (v4[0] == 127) {
                return true; // 루프백 127.0.0.0/8
            }
            if (v4[0] == 100 && v4[1] >= 64 && v4[1] <= 127) {
                return true; // Tailscale 100.64.0.0/10
            }
            if (v4[0] == 10) {
                return true; // 10.0.0.0/8
            }
            if (v4[0] == 172 && v4[1] >= 16 && v4[1] <= 31) {
                return true; // 172.16.0.0/12
            }
            if (v4[0] == 192 && v4[1] == 168) {
                return true; // 192.168.0.0/16
            }
            if (v4[0] == 169 && v4[1] == 254) {
                return true; // 링크로컬 169.254.0.0/16
            }
            return false;
        }
        if (h.contains(":")) {
            // IPv4-mapped IPv6 (::ffff:100.64.1.2)
            if (h.startsWith("::ffff:")) {
                int[] mapped = parseIpv4(h.substring("::ffff:".length()));
                return mapped != null && isAllowedPlainHttpHost(h.substring("::ffff:".length()));
            }
            if (h.equals("::1") || h.equals("0:0:0:0:0:0:0:1")) {
                return true; // IPv6 루프백
            }
            if (h.startsWith("fd7a:115c:a1e0:")) {
                return true; // Tailscale IPv6 fd7a:115c:a1e0::/48
            }
            int firstHextet = firstIpv6Hextet(h);
            if (firstHextet < 0) {
                return false;
            }
            if ((firstHextet & 0xFE00) == 0xFC00) {
                return true; // ULA fc00::/7
            }
            if ((firstHextet & 0xFFC0) == 0xFE80) {
                return true; // 링크로컬 fe80::/10
            }
            return false;
        }
        if (h.endsWith(".ts.net") && h.length() > ".ts.net".length()) {
            return true; // Tailscale MagicDNS
        }
        return false;
    }

    /** https:// 로 허용되는 호스트인지 검사한다(모든 도메인 허용, 0.0.0.0/:: 같은 미지정 주소만 거부). */
    public static boolean isAllowedHttpsHost(String host) {
        String h = normalizeHost(host == null ? "" : host);
        if (h.isEmpty()) {
            return false;
        }
        if (h.equals("0.0.0.0") || h.equals("::") || h.equals("0:0:0:0:0:0:0:0")) {
            return false;
        }
        int[] v4 = parseIpv4(h);
        if (v4 != null && v4[0] == 0) {
            return false;
        }
        return true;
    }

    private static String normalizeHost(String host) {
        String h = host.trim().toLowerCase(Locale.ROOT);
        if (h.startsWith("[") && h.endsWith("]") && h.length() > 2) {
            h = h.substring(1, h.length() - 1);
        }
        if (h.endsWith(".")) {
            h = h.substring(0, h.length() - 1);
        }
        return h;
    }

    private static int effectivePort(URI uri) {
        int p = uri.getPort();
        if (p != -1) {
            return p;
        }
        return "https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80;
    }

    /** 엄격한 IPv4 리터럴 파서. 리터럴이 아니면 null. (선행 0으로 8진수처럼 보이는 표기도 거부) */
    private static int[] parseIpv4(String host) {
        String[] parts = host.split("\\.", -1);
        if (parts.length != 4) {
            return null;
        }
        int[] out = new int[4];
        for (int i = 0; i < 4; i++) {
            String p = parts[i];
            if (p.isEmpty() || p.length() > 3) {
                return null;
            }
            if (p.length() > 1 && p.charAt(0) == '0') {
                return null;
            }
            int v = 0;
            for (int j = 0; j < p.length(); j++) {
                char c = p.charAt(j);
                if (c < '0' || c > '9') {
                    return null;
                }
                v = v * 10 + (c - '0');
            }
            if (v > 255) {
                return null;
            }
            out[i] = v;
        }
        return out;
    }

    private static int firstIpv6Hextet(String h) {
        int colon = h.indexOf(':');
        String head = colon < 0 ? h : h.substring(0, colon);
        if (head.isEmpty() || head.length() > 4) {
            return -1;
        }
        try {
            return Integer.parseInt(head, 16);
        } catch (NumberFormatException e) {
            return -1;
        }
    }
}
