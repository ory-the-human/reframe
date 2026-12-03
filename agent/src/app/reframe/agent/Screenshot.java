package app.reframe.agent;

import android.util.Log;

import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/** Captures the screen as root and uploads it, when the report's reply asks for it or the watchdog wants one. */
final class Screenshot {
    private Screenshot() {}

    static void send(final String server, final String key) {
        new Thread(new Runnable() {
            public void run() {
                try {
                    upload(server, key, capture());
                } catch (Exception e) {
                    Log.w(AgentService.TAG, "screenshot failed: " + e);
                }
            }
        }, AgentService.TAG + "-screenshot").start();
    }

    /** The screen as PNG bytes. */
    static byte[] capture() throws Exception {
        Process p = Runtime.getRuntime().exec(new String[] {"su", "-c", "screencap -p"});
        p.getOutputStream().close();
        java.io.ByteArrayOutputStream png = new java.io.ByteArrayOutputStream();
        LocalServer.copy(p.getInputStream(), png, Long.MAX_VALUE);
        p.getInputStream().close();
        if (p.waitFor() != 0 || png.size() == 0) throw new Exception("screencap failed");
        return png.toByteArray();
    }

    static void upload(String server, String key, byte[] png) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(server + "/agent/v1/screenshot").openConnection();
        try {
            c.setConnectTimeout(10 * 1000);
            c.setReadTimeout(30 * 1000);
            c.setRequestProperty("Authorization", "Bearer " + key);
            c.setRequestProperty("Content-Type", "image/png");
            c.setDoOutput(true);
            c.setFixedLengthStreamingMode(png.length);
            OutputStream out = c.getOutputStream();
            out.write(png);
            out.close();
            if (c.getResponseCode() != 200) throw new Exception("HTTP " + c.getResponseCode());
        } finally {
            c.disconnect();
        }
        Log.i(AgentService.TAG, "sent a screenshot");
    }
}
