package com.aki.remote;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Test;

public class AddressPolicyTest {

    private static String norm(String raw) throws AddressPolicy.InvalidAddressException {
        return AddressPolicy.normalizeBaseUrl(raw);
    }

    private static void assertRejected(String raw) {
        try {
            AddressPolicy.normalizeBaseUrl(raw);
            fail("거부돼야 할 주소가 통과함: " + raw);
        } catch (AddressPolicy.InvalidAddressException expected) {
            // ok
        }
    }

    @Test
    public void tailscaleAndLoopbackAndLanHttpAllowed() throws Exception {
        assertEquals("http://100.64.1.2:8765", norm("100.64.1.2:8765"));
        assertEquals("http://100.127.255.254:8765", norm("  http://100.127.255.254:8765/  "));
        assertEquals("http://localhost:8765", norm("http://localhost:8765"));
        assertEquals("http://127.0.0.1:8765", norm("http://127.0.0.1:8765/"));
        assertEquals("http://192.168.0.10:8765", norm("http://192.168.0.10:8765"));
        assertEquals("http://10.1.2.3:8765", norm("http://10.1.2.3:8765"));
        assertEquals("http://172.16.0.5:8765", norm("http://172.16.0.5:8765"));
        assertEquals("http://172.31.255.1:8765", norm("http://172.31.255.1:8765"));
        assertEquals("http://169.254.10.10:8765", norm("http://169.254.10.10:8765"));
        assertEquals("http://aki-pc.ts.net:8765", norm("http://AKI-PC.ts.net:8765"));
        assertEquals("http://[fd7a:115c:a1e0::1]:8765", norm("http://[fd7a:115c:a1e0::1]:8765"));
        assertEquals("http://[::1]:8765", norm("http://[::1]:8765"));
    }

    @Test
    public void httpsAnyHostAllowed() throws Exception {
        assertEquals("https://example.com", norm("https://example.com/"));
        assertEquals("https://aki.tail1234.ts.net", norm("https://aki.tail1234.ts.net"));
        assertEquals("https://192.168.0.10:8443/remote", norm("https://192.168.0.10:8443/remote"));
        assertRejected("https://0.0.0.0");
        assertRejected("https://[::]");
    }

    @Test
    public void publicAndExternalHttpRejected() {
        assertRejected("http://8.8.8.8:8765");
        assertRejected("http://100.63.1.1:8765");   // 100.64.0.0/10 밖
        assertRejected("http://100.128.0.1:8765");  // 100.64.0.0/10 밖
        assertRejected("http://172.32.0.5:8765");   // 172.16.0.0/12 밖
        assertRejected("http://0.0.0.0:8765");
        assertRejected("http://example.com:8765");
        assertRejected("http://100.64.1.2.evil.com:8765");
        assertRejected("http://100.x.y.z:8765");    // 예시 자리표시자는 호스트가 아님
        assertRejected("http://[2001:db8::1]:8765");
    }

    @Test
    public void malformedOrDangerousInputRejected() {
        assertRejected("");
        assertRejected("   ");
        assertRejected("javascript:alert(1)");
        assertRejected("ftp://100.64.1.2:8765");
        assertRejected("file:///etc/hosts");
        assertRejected("http://user:pass@100.64.1.2:8765");
        assertRejected("http://100.64.1.2:0");
        assertRejected("http://100.64.1.2:99999");
        assertRejected("http://100.64.1.2:8765/a b");
        assertRejected("http://010.064.001.002:8765");
    }

    @Test
    public void allowedUrlAndSameOriginChecks() {
        assertTrue(AddressPolicy.isAllowedUrl("http://100.64.1.2:8765/api/status"));
        assertTrue(AddressPolicy.isAllowedUrl("https://aki.tail1234.ts.net/api/status"));
        assertFalse(AddressPolicy.isAllowedUrl("http://8.8.8.8/api/status"));
        assertFalse(AddressPolicy.isAllowedUrl("file:///etc/passwd"));
        assertFalse(AddressPolicy.isAllowedUrl("javascript:alert(1)"));
        assertFalse(AddressPolicy.isAllowedUrl("http://user@100.64.1.2:8765/x"));

        assertTrue(AddressPolicy.isSameOrigin("http://100.64.1.2:8765/app.js", "http://100.64.1.2:8765"));
        assertTrue(AddressPolicy.isSameOrigin("http://100.64.1.2:8765", "http://100.64.1.2:8765/"));
        assertFalse(AddressPolicy.isSameOrigin("http://100.64.1.2:8766/app.js", "http://100.64.1.2:8765"));
        assertFalse(AddressPolicy.isSameOrigin("https://100.64.1.2:8765/app.js", "http://100.64.1.2:8765"));
        assertFalse(AddressPolicy.isSameOrigin("http://100.64.1.3:8765/app.js", "http://100.64.1.2:8765"));
        assertFalse(AddressPolicy.isSameOrigin("https://evil.example/x", "http://100.64.1.2:8765"));
    }
}
