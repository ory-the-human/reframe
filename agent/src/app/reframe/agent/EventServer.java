package app.reframe.agent;

import android.util.Log;

import java.io.BufferedInputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.ServerSocket;
import java.net.Socket;

/**
 * Listens for the server's pings on port 1993, on all interfaces: POST /v1/poke means
 * "check in now". Anything else gets a 404. No key: a forged poke only makes the agent
 * check in with its own server. One request per connection, handled in turn.
 */
final class EventServer extends Thread {
    static final int PORT = 1993;
    private static final int TIMEOUT_MS = 2 * 1000;
    private static final int MAX_HEAD = 8 * 1024;
    private static final int MAX_BODY = 1024;
    private static final long RETRY_MS = 5 * 1000;

    /** Whether it's listening, for the report. */
    volatile boolean listening;

    private final Runnable onPoke;

    EventServer(Runnable onPoke) {
        super(AgentService.TAG + "-events");
        this.onPoke = onPoke;
    }

    /** Listens again whenever the socket fails, and keeps trying while the port is taken. */
    public void run() {
        while (true) {
            ServerSocket server = null;
            try {
                server = new ServerSocket(PORT, 8);
                listening = true;
                Log.i(AgentService.TAG, "listening for pings on " + PORT);
                while (true) {
                    Socket s = server.accept();
                    try {
                        s.setSoTimeout(TIMEOUT_MS);
                        serve(s);
                    } catch (Exception e) {
                        Log.w(AgentService.TAG, "ping: " + e);
                    } finally {
                        try {
                            s.close();
                        } catch (Exception ignored) {
                        }
                    }
                }
            } catch (Exception e) {
                Log.w(AgentService.TAG, "ping listener stopped: " + e);
            } finally {
                listening = false;
                if (server != null) {
                    try {
                        server.close();
                    } catch (Exception ignored) {
                    }
                }
            }
            try {
                Thread.sleep(RETRY_MS);
            } catch (InterruptedException stop) {
                return;
            }
        }
    }

    private void serve(Socket s) throws Exception {
        InputStream in = new BufferedInputStream(s.getInputStream());
        String head = readHead(in);
        String[] lines = head.split("\r?\n");
        String[] request = lines[0].split(" ");
        int length = 0;
        for (String line : lines) {
            if (line.toLowerCase().startsWith("content-length:")) {
                try {
                    length = Integer.parseInt(line.substring(15).trim());
                } catch (NumberFormatException ignored) {
                }
            }
        }
        // Read and ignore the body, up to 1 KB.
        byte[] body = new byte[MAX_BODY];
        for (int n = 0, r, want = Math.max(0, Math.min(length, MAX_BODY)); n < want && (r = in.read(body, n, want - n)) > 0; ) n += r;
        boolean poke = request.length >= 2 && "POST".equals(request[0]) && "/v1/poke".equals(request[1].split("\\?")[0]);
        OutputStream out = s.getOutputStream();
        out.write((poke ? "HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n"
                : "HTTP/1.1 404 Not Found\r\nContent-Type: text/plain\r\nContent-Length: 9\r\nConnection: close\r\n\r\nNot found")
                .getBytes("ISO-8859-1"));
        out.flush();
        if (poke) onPoke.run();
    }

    /** The request line and headers, up to the blank line. */
    private static String readHead(InputStream in) throws Exception {
        StringBuilder head = new StringBuilder();
        int c;
        while ((c = in.read()) != -1 && head.length() < MAX_HEAD) {
            head.append((char) c);
            int n = head.length();
            if (n >= 2 && head.charAt(n - 1) == '\n' && (head.charAt(n - 2) == '\n' || (n >= 4 && head.substring(n - 4).equals("\r\n\r\n")))) break;
        }
        return head.toString();
    }
}
