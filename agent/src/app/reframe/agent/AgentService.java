package app.reframe.agent;

import android.app.Notification;
import android.app.Service;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.net.wifi.WifiManager;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.os.PowerManager;
import android.os.SystemClock;
import android.provider.Settings;
import android.text.format.Formatter;
import android.util.DisplayMetrics;
import android.util.Log;
import android.view.WindowManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.TimeZone;

/**
 * The reframe agent: keeps the frame's screen on its schedule and the room light,
 * keeps the clock right, keeps the frame set up as reframe left it (Watchdog), and
 * reports the frame's health to the reframe server.
 *
 * It calls the server (docs/agent.md), at once when the server pings it (EventServer),
 * and keeps working on its last config while the server is unreachable. Started at boot, and by reframe with the
 * extras "server" (base URL) and "key" (the frame's agent key) to set it up.
 */
public class AgentService extends Service {
    static final String TAG = "reframe-agent";
    private static final long CLOCK_SLACK_MS = 10 * 1000;
    private static final int HTTP_TIMEOUT_MS = 10 * 1000;
    private static final long CHECK_IN_GAP_MS = 2 * 1000;  // at most one check-in this often on pings

    private HandlerThread thread, watchdogThread;
    private Handler handler, watchdogHandler;
    private PowerManager.WakeLock wakeLock;
    private Screen screen;
    private volatile JSONObject config;
    private boolean refetch = true;
    private long nextReport;
    private float ambient = Float.NaN;
    private JSONArray fixes = new JSONArray();
    private String version = "?";
    private Watchdog watchdog;
    private Updater updater;
    private Mirror mirror;
    private LocalServer localServer;
    private EventServer events;
    private long lastCheckIn = -CHECK_IN_GAP_MS;  // elapsedRealtime
    private boolean checkInPending, copyPending;
    private String reported;  // the screen's and the slideshow's state in the last report sent
    private final Slideshow slideshow = new Slideshow();

    @Override
    public void onCreate() {
        super.onCreate();
        Notification note = new Notification.Builder(this)
                .setContentTitle("reframe agent")
                .setSmallIcon(android.R.drawable.ic_menu_gallery)
                .setPriority(Notification.PRIORITY_MIN)
                .build();
        startForeground(1, note);

        try {
            version = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (Exception ignored) {
        }
        PowerManager power = (PowerManager) getSystemService(POWER_SERVICE);
        screen = new Screen(power, prefs());
        screen.resolver = getContentResolver();
        // First: at boot the kiosk is already waiting for the slideshow.
        mirror = new Mirror(this);
        localServer = new LocalServer(mirror, new Wifi(this), screen, slideshow);
        localServer.start();
        // The frame is always plugged in; staying awake keeps the light sensor and
        // the schedule running while the screen is off.
        wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, TAG);
        wakeLock.acquire();
        config = loadConfig();
        applySlideshow(config);
        loadPendingFixes();
        updater = new Updater(this, prefs());

        thread = new HandlerThread(TAG);
        thread.start();
        handler = new Handler(thread.getLooper());

        SensorManager sensors = (SensorManager) getSystemService(SENSOR_SERVICE);
        listen(sensors, Sensor.TYPE_LIGHT);
        listen(sensors, Sensor.TYPE_AMBIENT_TEMPERATURE);

        registerReceiver(new BroadcastReceiver() {
            @Override
            public void onReceive(Context context, Intent intent) {
                final long now = SystemClock.elapsedRealtime();
                handler.post(new Runnable() {
                    public void run() {
                        screen.onScreenOn(now);
                    }
                });
            }
        }, new IntentFilter(Intent.ACTION_SCREEN_ON), null, handler);

        watchdog = new Watchdog(this, new Watchdog.Host() {
            public JSONObject config() {
                return config;
            }

            public boolean screenOn() {
                return screen.isOn();
            }

            public void fixed(String what) {
                addFix(what, System.currentTimeMillis() / 1000, null);
            }

            public void fixed(String what, String detail) {
                addFix(what, System.currentTimeMillis() / 1000, detail);
            }

            public long lastSlideshowRequest() {
                return localServer.lastSlideshowRequest;
            }

            public boolean slideshowReady() {
                return mirror.ready();
            }

            public void screenshot(final byte[] png) {
                final String server = prefs().getString("server", null), key = prefs().getString("key", null);
                if (server == null || key == null) return;
                new Thread(new Runnable() {
                    public void run() {
                        try {
                            Screenshot.upload(server, key, png);
                        } catch (Exception e) {
                            Log.w(TAG, "screenshot failed: " + e);
                        }
                    }
                }, TAG + "-screenshot").start();
            }

            public void reboot(final String why) {
                addFix(why, System.currentTimeMillis() / 1000, null);
                handler.post(new Runnable() {
                    public void run() {
                        talkToServer();
                        savePendingFixes();
                        Root.run("reboot");
                    }
                });
            }
        });
        watchdogThread = new HandlerThread(TAG + "-watchdog");
        watchdogThread.start();
        watchdogHandler = new Handler(watchdogThread.getLooper());
        watchdogHandler.postDelayed(new Runnable() {
            public void run() {
                try {
                    watchdog.check();
                } catch (Exception e) {
                    Log.e(TAG, "watchdog failed", e);
                }
                watchdogHandler.postDelayed(this, Watchdog.CHECK_MS);
            }
        }, Watchdog.CHECK_MS);
        new Thread(mirror, TAG + "-mirror").start();
        events = new EventServer(new Runnable() {
            public void run() {
                poke();
            }
        });
        events.start();
        handler.post(tick);
        Log.i(TAG, "agent " + version + " started");
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && intent.hasExtra("server") && intent.hasExtra("key")) {
            prefs().edit()
                    .putString("server", intent.getStringExtra("server").replaceAll("/+$", ""))
                    .putString("key", intent.getStringExtra("key"))
                    .apply();
            Log.i(TAG, "set up for " + intent.getStringExtra("server"));
            handler.post(new Runnable() {
                public void run() {
                    refetch = true;
                    nextReport = 0;
                }
            });
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        thread.quit();
        watchdogThread.quit();
        wakeLock.release();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void listen(SensorManager sensors, int type) {
        Sensor sensor = sensors.getDefaultSensor(type);
        if (sensor == null) return;
        sensors.registerListener(new SensorEventListener() {
            public void onSensorChanged(SensorEvent event) {
                if (event.sensor.getType() == Sensor.TYPE_LIGHT) {
                    screen.onLight(event.values[0], SystemClock.elapsedRealtime());
                } else {
                    ambient = event.values[0];
                }
            }

            public void onAccuracyChanged(Sensor s, int accuracy) {}
        }, sensor, SensorManager.SENSOR_DELAY_NORMAL, handler);
    }

    private final Runnable tick = new Runnable() {
        public void run() {
            long now = SystemClock.elapsedRealtime();
            try {
                screen.tick(config == null ? null : config.optJSONObject("screen"), now);
                int outside = screen.outsideBrightness(now);
                if (outside >= 0) {
                    // Set with Android's own controls: it becomes the frame's setting on the server.
                    mirror.change(new JSONObject().put("brightness", outside == 0 ? JSONObject.NULL : (Object) outside));
                    mirror.wake();
                }
                // The screen or the slideshow changed here (a touch, the dark, a hold ending, a new photo): tell the server now.
                if (reported != null && !reported.equals(state())) checkInSoon(false);
                if (now >= nextReport) {
                    nextReport = now + 1000L * (config == null ? 60 : config.optInt("report_seconds", 60));
                    talkToServer();
                }
            } catch (Exception e) {
                Log.e(TAG, "tick failed", e);
            }
            handler.postDelayed(this, 1000);
        }
    };

    /** The server pinged: check in now, or when 2 s have passed since the last check-in. Pings meanwhile add nothing. */
    private void poke() {
        checkInSoon(true);
    }

    /** Checks in within the rate limit; `copy` also runs a copy round of the slideshow. */
    private void checkInSoon(final boolean copy) {
        handler.post(new Runnable() {
            public void run() {
                if (copy) copyPending = true;
                if (checkInPending) return;
                checkInPending = true;
                handler.postDelayed(checkIn, Math.max(0, lastCheckIn + CHECK_IN_GAP_MS - SystemClock.elapsedRealtime()));
            }
        });
    }

    private final Runnable checkIn = new Runnable() {
        public void run() {
            checkInPending = false;
            long now = SystemClock.elapsedRealtime();
            nextReport = now + 1000L * (config == null ? 60 : config.optInt("report_seconds", 60));
            if (copyPending) mirror.wake();
            copyPending = false;
            try {
                talkToServer();
                // A new hold or brightness applies now rather than at the next tick.
                screen.tick(config == null ? null : config.optJSONObject("screen"), SystemClock.elapsedRealtime());
            } catch (Exception e) {
                Log.e(TAG, "check-in failed", e);
            }
        }
    };

    private void talkToServer() {
        lastCheckIn = SystemClock.elapsedRealtime();
        String server = prefs().getString("server", null);
        String key = prefs().getString("key", null);
        if (server == null || key == null) return;
        try {
            if (refetch || config == null) fetchConfig(server, key);
            // Fixes found while this report is on its way go into the next one.
            JSONArray sending;
            synchronized (this) {
                sending = fixes;
                fixes = new JSONArray();
            }
            JSONObject reply;
            try {
                reply = new JSONObject(call(server + "/agent/v1/report", key, report(sending)));
            } catch (Exception e) {
                synchronized (this) {
                    for (int i = 0; i < fixes.length(); i++) sending.put(fixes.get(i));
                    fixes = sending;
                }
                throw e;
            }
            if (reply.optBoolean("screenshot")) Screenshot.send(server, key);
            if (reply.optBoolean("reboot")) Root.run("reboot");
            JSONArray actions = reply.optJSONArray("slideshow_actions");
            for (int i = 0; actions != null && i < actions.length(); i++) {
                JSONObject a = actions.optJSONObject(i);
                if (a != null) slideshow.add(a.optString("id", null), a.optString("action", null), SystemClock.elapsedRealtime());
            }
            if (!reply.optString("config_version").equals(config.optString("version"))) {
                fetchConfig(server, key);
                // This report had the old state: send the new one once it's applied, not a minute later.
                poke();
            }
            updater.check(config.optJSONObject("agent"), server, key);
        } catch (Exception e) {
            Log.w(TAG, "server unreachable: " + e);
        }
    }

    private void fetchConfig(String server, String key) throws Exception {
        refetch = true;
        JSONObject fresh = new JSONObject(call(server + "/agent/v1/config", key, null));
        config = fresh;
        applySlideshow(fresh);
        saveConfig(fresh);
        refetch = false;
        Log.i(TAG, "config " + fresh.optString("version"));
    }

    private void applySlideshow(JSONObject c) {
        JSONObject s = c == null ? null : c.optJSONObject("slideshow");
        slideshow.paused = s != null && s.optBoolean("paused");
    }

    private int brightness() {
        return screen.brightnessValue();
    }

    private String brightnessMode() {
        return screen.brightnessMode();
    }

    /** What the report says about the screen (apart from the light) and the slideshow, as one string to compare. */
    private String state() {
        return screen.isOn() + " " + screen.why + " " + screen.holdId + " " + screen.holdEnded + " " + brightness()
                + " " + brightnessMode() + " " + slideshow.state();
    }

    private JSONObject report(JSONArray sending) throws Exception {
        JSONObject r = new JSONObject();
        r.put("agent_version", version);
        r.put("config_version", config == null ? null : config.optString("version"));
        SimpleDateFormat iso = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssZ", Locale.US);
        r.put("time", iso.format(new Date()));
        r.put("timezone", TimeZone.getDefault().getID());
        Stats.fill(r, ambient);
        reported = state();
        JSONObject s = new JSONObject();
        s.put("on", screen.isOn());
        s.put("why", screen.why);
        String hold = screen.holdId, ended = screen.holdEnded;
        s.put("hold", hold == null ? JSONObject.NULL : hold);
        s.put("hold_ended", ended == null ? JSONObject.NULL : ended);
        if (!Float.isNaN(screen.lux)) {
            s.put("lux", screen.lux);
            s.put("lux_age_seconds", (SystemClock.elapsedRealtime() - screen.luxAt) / 1000);
        }
        s.put("brightness", brightness());
        String mode = brightnessMode();
        if (mode != null) s.put("brightness_mode", mode);
        if ("auto".equals(mode)) {
            Object[] level = screen.level();
            if (level != null) s.put("brightness_level", level[1]).put("brightness_level_from", level[0]);
        }
        // The panel's real size, with the status and navigation bars: the server sizes photos to it.
        DisplayMetrics size = new DisplayMetrics();
        ((WindowManager) getSystemService(Context.WINDOW_SERVICE)).getDefaultDisplay().getRealMetrics(size);
        s.put("width", size.widthPixels);
        s.put("height", size.heightPixels);
        r.put("screen", s);
        r.put("slideshow", slideshowReport());
        r.put("foreground", Stats.foreground());
        r.put("adb", watchdog.adbState);
        r.put("fixes", sending);
        r.put("update_error", updater.error());
        if (mirror.ready()) r.put("local_port", LocalServer.PORT);
        if (events.listening) r.put("events_port", EventServer.PORT);
        int ip = ((WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE)).getConnectionInfo().getIpAddress();
        if (ip != 0) r.put("ip", Formatter.formatIpAddress(ip));
        return r;
    }

    private JSONObject slideshowReport() throws Exception {
        JSONObject r = new JSONObject();
        String id = slideshow.showingId();
        r.put("showing", id == null ? JSONObject.NULL
                : new JSONObject().put("id", id).put("kind", slideshow.kind()).put("since", slideshow.since()));
        Boolean paused = slideshow.pagePaused();
        r.put("paused", paused == null ? JSONObject.NULL : paused);
        return r;
    }

    /** GET (body null) or POST JSON; returns the response body. Also sets the clock from the reply. */
    private String call(String url, String key, JSONObject body) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        try {
            c.setConnectTimeout(HTTP_TIMEOUT_MS);
            c.setReadTimeout(HTTP_TIMEOUT_MS);
            c.setRequestProperty("Authorization", "Bearer " + key);
            if (body != null) {
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json");
                OutputStream out = c.getOutputStream();
                out.write(body.toString().getBytes("UTF-8"));
                out.close();
            }
            int status = c.getResponseCode();
            if (status != 200) throw new Exception("HTTP " + status + " from " + url);
            checkClock(c.getDate());
            return Root.read(c.getInputStream());
        } finally {
            c.disconnect();
        }
    }

    /** Nothing else sets the clock on a kiosk frame, and it starts in 1970 after a reboot. */
    private void checkClock(long serverMs) throws Exception {
        if (serverMs <= 0) return;
        long off = System.currentTimeMillis() - serverMs;
        if (Math.abs(off) < CLOCK_SLACK_MS) return;
        SimpleDateFormat set = new SimpleDateFormat("MMddHHmmyyyy.ss", Locale.US);
        set.setTimeZone(TimeZone.getTimeZone("UTC"));
        if (Root.run("date -u " + set.format(new Date(serverMs))) != null) {
            addFix("Set the clock from the server (it was " + describe(off) + ")", serverMs / 1000, null);
        }
    }

    /** Something the agent put right, for the next report; `detail` (may be null) is shown folded under it. */
    private synchronized void addFix(String what, long at, String detail) {
        Log.i(TAG, what);
        try {
            JSONObject fix = new JSONObject();
            fix.put("at", at);
            fix.put("what", what);
            if (detail != null) fix.put("detail", detail);
            fixes.put(fix);
        } catch (Exception ignored) {
        }
    }

    /** Fixes not sent before a reboot go into the first report after it. */
    private synchronized void savePendingFixes() {
        if (fixes.length() > 0) prefs().edit().putString("pending_fixes", fixes.toString()).commit();
    }

    private synchronized void loadPendingFixes() {
        String saved = prefs().getString("pending_fixes", null);
        if (saved == null) return;
        try {
            JSONArray pending = new JSONArray(saved);
            for (int i = 0; i < pending.length(); i++) fixes.put(pending.get(i));
        } catch (Exception ignored) {
        }
        prefs().edit().remove("pending_fixes").apply();
    }

    private static String describe(long offMs) {
        long s = Math.abs(offMs) / 1000;
        String amount = s < 120 ? s + " s" : s < 7200 ? s / 60 + " min" : s < 172800 ? s / 3600 + " h" : s / 86400 + " days";
        return amount + (offMs > 0 ? " ahead" : " behind");
    }

    private SharedPreferences prefs() {
        return getSharedPreferences("agent", MODE_PRIVATE);
    }

    private File configFile() {
        return new File(getFilesDir(), "config.json");
    }

    private JSONObject loadConfig() {
        String text = Stats.readFile(configFile());
        try {
            return text == null ? null : new JSONObject(text);
        } catch (Exception e) {
            return null;
        }
    }

    private void saveConfig(JSONObject c) throws Exception {
        File tmp = new File(getFilesDir(), "config.json.tmp");
        FileOutputStream out = new FileOutputStream(tmp);
        out.write(c.toString().getBytes("UTF-8"));
        out.close();
        if (!tmp.renameTo(configFile())) throw new Exception("couldn't save the config");
    }
}
