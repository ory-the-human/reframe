package app.reframe.agent;

import android.os.Build;

import java.text.SimpleDateFormat;
import java.util.Locale;

/**
 * The shell commands whose output or behaviour differs between Android versions, in one
 * place. CURRENT is chosen by Build.VERSION.SDK_INT. Only versions tested on a frame have
 * an implementation; on any other this base class answers null or false ("don't know"),
 * and the agent leaves that check alone rather than guessing.
 *
 * Commands that work the same on every version (su, pm, am, settings, screencap,
 * input keyevent) stay where they're used.
 */
class AndroidVersion {
    static final AndroidVersion CURRENT = forSdk(Build.VERSION.SDK_INT);

    static AndroidVersion forSdk(int sdk) {
        switch (sdk) {
            case 23: return new Android6();
            // Another Android version: add a case and a subclass for it here, once tested on a frame.
            default: return new AndroidVersion();
        }
    }

    /** The app on screen, e.g. uk.nktnet.webviewkiosk, or null. */
    String foreground() {
        return null;
    }

    /** The newest app crash in Android's dropbox from the last hour, trimmed to `chars`, or null. */
    String lastCrash(int chars) {
        return null;
    }

    /** Network adb's port (0 or less when it's off), or null when adb isn't on the network or this version is unknown. */
    Integer adbPort() {
        return null;
    }

    /** Turns network adb off until the next power-on. */
    boolean closeAdb() {
        return false;
    }

    /** Restarts adbd, keeping its port. */
    boolean restartAdb() {
        return false;
    }

    /** Android 6.0 (SDK 23), as on the Cozyla. */
    static final class Android6 extends AndroidVersion {
        private static final long HOUR_MS = 60 * 60 * 1000L;

        @Override
        String foreground() {
            // Filtered here rather than with grep: the frame's grep crashes as it exits.
            String out = Root.run("dumpsys activity activities");
            if (out == null) return null;
            for (String line : out.split("\n")) {
                if (!line.contains("mFocusedActivity")) continue;
                for (String word : line.trim().split("\\s+")) {
                    int slash = word.indexOf('/');
                    if (slash > 0) return word.substring(0, slash);
                }
            }
            return null;
        }

        @Override
        String lastCrash(int chars) {
            String out = Root.run("dumpsys dropbox --print data_app_crash");
            if (out == null) return null;
            // Entries start after a line of "=", with "2026-12-02 10:00:00 data_app_crash (text, 123 bytes)".
            int at = out.lastIndexOf("========================================");
            if (at < 0) return null;
            String entry = out.substring(at).replaceFirst("^=+\\s*", "").trim();
            if (!entry.contains("data_app_crash")) return null;
            try {
                long when = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).parse(entry.substring(0, 19)).getTime();
                if (Math.abs(System.currentTimeMillis() - when) > HOUR_MS) return null;
            } catch (Exception ignored) {
            }
            return entry.length() > chars ? entry.substring(0, chars) + "…" : entry;
        }

        @Override
        Integer adbPort() {
            String port = Root.run("getprop service.adb.tcp.port");
            try {
                return Integer.parseInt(port == null ? "" : port.trim());
            } catch (NumberFormatException e) {
                return null;  // unset: adb isn't on the network
            }
        }

        @Override
        boolean closeAdb() {
            return Root.run("setprop service.adb.tcp.port -1; stop adbd; start adbd") != null;
        }

        @Override
        boolean restartAdb() {
            return Root.run("stop adbd; start adbd") != null;
        }
    }
}
