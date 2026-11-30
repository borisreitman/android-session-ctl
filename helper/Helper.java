// The resident helper: stays connected to UI Automation on the phone and answers the CLI (android_session_ctl/helper.py).
// Run by `app_process` as the shell user. Not part of any app, and knows nothing about any app.
//
// Both ends sign with Ed25519, and no key is shared:
//   - The computer holds a private key. This program is built with the public half (CLI_KEY), and obeys no other.
//   - This program makes its own pair at each start. The private half is only ever in its memory; the public half
//     goes in a file only the shell user can read. So an app that took the socket's name first could not pose as it.
//
// One request per connection, in lines of JSON. New nonces make each signature good once.
//   CLI:    {"nonce": <random>}
//   helper: {"nonce": <random>, "signature": over "helper" and both nonces}
//   CLI:    {"request": <the request, as a string of JSON>, "signature": over "cli", both nonces and that string}
//   helper: {"ok": true, ...} or {"ok": false, "code": ..., "error": ...}
// Operations: ping, dump, changed, tap, set-text, stop.
// When nothing has been asked for a while, it stops the screen recording, and later leaves.
// When it starts and before it leaves, it removes the temporary pictures and files put on the phone.
//
// UI Automation is reached through Android's internal classes, by reflection, as `uiautomator` itself does.
package com.androidsessionctl;

import android.accessibilityservice.AccessibilityServiceInfo;
import android.app.UiAutomation;
import android.graphics.Point;
import android.graphics.Rect;
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.os.Bundle;
import android.os.HandlerThread;
import android.os.Looper;
import android.os.Process;
import android.os.SystemClock;
import android.system.Os;
import android.system.OsConstants;
import android.util.Xml;
import android.view.Display;
import android.view.InputDevice;
import android.view.MotionEvent;
import android.view.accessibility.AccessibilityNodeInfo;

import org.json.JSONArray;
import org.json.JSONObject;
import org.xmlpull.v1.XmlPullParser;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileDescriptor;
import java.io.IOException;
import java.io.InputStream;
import java.io.StringReader;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.KeyFactory;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.PrivateKey;
import java.security.PublicKey;
import java.security.SecureRandom;
import java.security.Signature;
import java.security.spec.X509EncodedKeySpec;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public final class Helper {
    /** Raise this with every change here; the CLI reads it from this line and warns when the phone's is older. */
    static final int VERSION = 5;

    /** The computer's public key, put here when the helper is built for it (android_session_ctl/helper.py). */
    static final String CLI_KEY = "";

    static final String SOCKET = "android-session-ctl-helper";
    static final String DIR = "/data/local/tmp/android-session-ctl";
    /** Where pictures and other files go, under shared storage: temporary all (android_session_ctl/driver.py). */
    static final String PICTURES = "Pictures/android-session-ctl";
    static final String FILES = "Documents/android-session-ctl";
    private static final String STORAGE = "/storage/emulated/0";
    private static final int ROOT_UID = 0;
    private static final int SHELL_UID = 2000;
    private static final int MAX_REQUEST = 1024 * 1024;
    private static final int KEPT_DUMPS = 8;
    private static final Pattern BOUNDS = Pattern.compile("\\[(-?\\d+),(-?\\d+)\\]\\[(-?\\d+),(-?\\d+)\\]");

    private final UiAutomation automation;
    private final PrivateKey own;
    private final PublicKey cli;
    private final long started = SystemClock.uptimeMillis();

    // UI events: a count, and when the last one came. Guarded by `events`.
    private final Object events = new Object();
    private long eventCount;
    private long lastEvent;

    // Recent dumps, which a tap is checked against. Guarded by `this`, as is every use of the tree.
    private final Map<String, String> dumps = new LinkedHashMap<String, String>() {
        @Override
        protected boolean removeEldestEntry(Map.Entry<String, String> eldest) {
            return size() > KEPT_DUMPS;
        }
    };
    private long dumpCount;

    // For what is done when idle. Guarded by `events`.
    private int busy;
    private long lastUse = SystemClock.uptimeMillis();

    private volatile boolean leaving;

    /** A request that was understood and refused. Nothing was done. */
    private static final class Refused extends Exception {
        final String code;

        Refused(String code, String message) {
            super(message);
            this.code = code;
        }
    }

    private Helper(UiAutomation automation, PrivateKey own, PublicKey cli) {
        this.automation = automation;
        this.own = own;
        this.cli = cli;
    }

    public static void main(String[] args) {
        if (args.length == 1 && args[0].equals("--version")) {
            System.out.println(VERSION + " " + CLI_KEY);
            return;
        }
        try {
            long idleMinutes = args.length > 0 ? Long.parseLong(args[0]) : 10;
            run(idleMinutes);
        } catch (Throwable e) {
            e.printStackTrace();
            System.exit(1);
        }
    }

    private static void run(long idleMinutes) throws Exception {
        int uid = Process.myUid();
        if (uid != SHELL_UID && uid != ROOT_UID) throw new IllegalStateException("run this as the shell user");
        // First, so that a second helper stops here without disturbing the first one.
        LocalServerSocket server = new LocalServerSocket(SOCKET);
        if (CLI_KEY.isEmpty()) throw new IllegalStateException("built without a computer's key");
        PublicKey cli = KeyFactory.getInstance("Ed25519")
                .generatePublic(new X509EncodedKeySpec(Base64.getDecoder().decode(CLI_KEY)));
        KeyPair own = KeyPairGenerator.getInstance("Ed25519").generateKeyPair();
        Looper.prepareMainLooper();
        UiAutomation automation = connect();

        Helper helper = new Helper(automation, own.getPrivate(), cli);
        automation.setOnAccessibilityEventListener(event -> helper.noteEvent());
        removeTemporaryFiles(); // before the key is out, so before any command goes on to add a file
        writePrivate(DIR + "/helper.pub", Base64.getEncoder().encodeToString(own.getPublic().getEncoded()));
        helper.watchForIdleness(idleMinutes * 60_000);
        System.out.println("helper " + VERSION + " ready, pid " + Process.myPid());

        while (true) {
            LocalSocket client = server.accept();
            new Thread(() -> helper.serve(client)).start();
        }
    }

    /** As `uiautomator dump` connects, except that accessibility services such as TalkBack keep running. */
    private static UiAutomation connect() throws Exception {
        HandlerThread thread = new HandlerThread("UiAutomation");
        thread.start();
        Class<?> connectionType = Class.forName("android.app.IUiAutomationConnection");
        Object connection = Class.forName("android.app.UiAutomationConnection").getConstructor().newInstance();
        UiAutomation automation = UiAutomation.class.getConstructor(Looper.class, connectionType)
                .newInstance(thread.getLooper(), connection);
        UiAutomation.class.getMethod("connect", int.class)
                .invoke(automation, UiAutomation.FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES);
        AccessibilityServiceInfo info = automation.getServiceInfo();
        info.flags |= AccessibilityServiceInfo.FLAG_INCLUDE_NOT_IMPORTANT_VIEWS;
        automation.setServiceInfo(info);
        return automation;
    }

    private static String randomHex(int bytes) {
        byte[] random = new byte[bytes];
        new SecureRandom().nextBytes(random);
        return hex(random);
    }

    private static String hex(byte[] bytes) {
        StringBuilder hex = new StringBuilder();
        for (byte b : bytes) hex.append(String.format("%02x", b & 0xff));
        return hex.toString();
    }

    private static void writePrivate(String path, String content) throws Exception {
        new File(path).delete();
        FileDescriptor file = Os.open(path, OsConstants.O_WRONLY | OsConstants.O_CREAT | OsConstants.O_EXCL, 0600);
        try {
            byte[] bytes = content.getBytes(StandardCharsets.UTF_8);
            Os.write(file, bytes, 0, bytes.length);
        } finally {
            Os.close(file);
        }
    }

    // ---- serving ---------------------------------------------------------------

    private void serve(LocalSocket client) {
        try (LocalSocket socket = client) {
            // Anyone may try this name. Only adb (shell) and root are let in, and only the computer's signature obeyed.
            int peer = socket.getPeerCredentials().getUid();
            if (peer != SHELL_UID && peer != ROOT_UID) return;
            // Unanswered, so that no command goes on to add a file that is about to be removed.
            if (leaving) return;
            socket.setSoTimeout(5000);
            String theirs = new JSONObject(readLine(socket.getInputStream())).getString("nonce");
            String mine = randomHex(16);
            reply(socket, new JSONObject().put("nonce", mine).put("signature", sign("helper\n" + theirs + "\n" + mine)));
            JSONObject signed = new JSONObject(readLine(socket.getInputStream()));
            String body = signed.optString("request");
            if (!fromCli("cli\n" + theirs + "\n" + mine + "\n" + body, signed.optString("signature"))) {
                reply(socket, failure("key", "not signed by the computer this helper was built for"));
                return;
            }
            JSONObject request = new JSONObject(body);
            String op = request.optString("op");
            if (op.equals("stop")) {
                reply(socket, new JSONObject().put("ok", true));
                exit();
                return;
            }
            use(1);
            try {
                reply(socket, handle(op, request));
            } finally {
                use(-1);
            }
        } catch (Exception e) {
            System.err.println("request failed: " + e);
        }
    }

    private String sign(String message) throws Exception {
        Signature signer = Signature.getInstance("Ed25519");
        signer.initSign(own);
        signer.update(message.getBytes(StandardCharsets.UTF_8));
        return Base64.getEncoder().encodeToString(signer.sign());
    }

    private boolean fromCli(String message, String signature) {
        try {
            Signature check = Signature.getInstance("Ed25519");
            check.initVerify(cli);
            check.update(message.getBytes(StandardCharsets.UTF_8));
            return check.verify(Base64.getDecoder().decode(signature));
        } catch (Exception malformed) {
            return false;
        }
    }

    private JSONObject handle(String op, JSONObject request) throws Exception {
        try {
            JSONObject answer;
            switch (op) {
                case "ping":
                    answer = ping();
                    break;
                case "dump":
                    answer = dump(request.optLong("quiet", 500), request.optLong("timeout", 3000));
                    break;
                case "changed":
                    answer = changed(request.getLong("after"), request.optLong("timeout", 1000));
                    break;
                case "tap":
                    answer = tap(request.getString("dump"), request.getInt("x"), request.getInt("y"));
                    break;
                case "set-text":
                    answer = setText(request);
                    break;
                default:
                    throw new Refused("unknown", "unknown operation '" + op + "'");
            }
            return answer.put("ok", true);
        } catch (Refused e) {
            return failure(e.code, e.getMessage());
        } catch (Exception e) {
            e.printStackTrace();
            return failure("failed", String.valueOf(e.getCause() != null ? e.getCause() : e));
        }
    }

    private static JSONObject failure(String code, String message) throws Exception {
        return new JSONObject().put("ok", false).put("code", code).put("error", message);
    }

    private static String readLine(InputStream in) throws IOException {
        ByteArrayOutputStream line = new ByteArrayOutputStream();
        int b;
        while ((b = in.read()) != -1 && b != '\n') {
            if (line.size() >= MAX_REQUEST) throw new IOException("request too long");
            line.write(b);
        }
        return line.toString("UTF-8");
    }

    private static void reply(LocalSocket socket, JSONObject answer) throws IOException {
        socket.getOutputStream().write((answer + "\n").getBytes(StandardCharsets.UTF_8));
        socket.getOutputStream().flush();
    }

    // ---- operations ------------------------------------------------------------

    private JSONObject ping() throws Exception {
        return new JSONObject().put("version", VERSION).put("pid", Process.myPid())
                .put("seconds", (SystemClock.uptimeMillis() - started) / 1000);
    }

    private void noteEvent() {
        synchronized (events) {
            eventCount++;
            lastEvent = SystemClock.uptimeMillis();
            events.notifyAll();
        }
    }

    /**
     * Wait until no UI event has come for `quiet` ms, counted from now at the earliest: an action just sent
     * may not have caused its first event yet. False if the screen was still busy after `timeout` ms.
     */
    private boolean awaitQuiet(long quiet, long timeout) throws InterruptedException {
        long start = SystemClock.uptimeMillis();
        synchronized (events) {
            while (true) {
                long now = SystemClock.uptimeMillis();
                long still = quiet - (now - Math.max(lastEvent, start));
                if (still <= 0) return true;
                long left = timeout - (now - start);
                if (left <= 0) return false;
                events.wait(Math.max(1, Math.min(still, left)));
            }
        }
    }

    private JSONObject dump(long quiet, long timeout) throws Exception {
        boolean idle = awaitQuiet(quiet, timeout); // an animating screen is dumped anyway, and said to be
        long seen;
        synchronized (events) {
            seen = eventCount; // before reading, so that a change during the dump counts as one after it
        }
        synchronized (this) {
            JSONArray hints = new JSONArray();
            String xml = readTree(hints);
            String id = Process.myPid() + "-" + (++dumpCount);
            dumps.put(id, xml);
            return new JSONObject().put("xml", xml).put("hints", hints).put("id", id).put("seq", seen).put("idle", idle);
        }
    }

    /** Wait for a UI event after number `after`. */
    private JSONObject changed(long after, long timeout) throws Exception {
        long end = SystemClock.uptimeMillis() + Math.min(timeout, 30_000);
        synchronized (events) {
            while (eventCount <= after) {
                long left = end - SystemClock.uptimeMillis();
                if (left <= 0) break;
                events.wait(left);
            }
            return new JSONObject().put("changed", eventCount > after).put("seq", eventCount);
        }
    }

    // A connection that lasts keeps a cache of the tree, which can fall behind the screen.
    private void clearCache() throws Exception {
        try {
            UiAutomation.class.getMethod("clearCache").invoke(automation); // Android 14 and later
            return;
        } catch (NoSuchMethodException older) {
            // fall through
        }
        Class<?> type = Class.forName("android.view.accessibility.AccessibilityInteractionClient");
        Object client = type.getMethod("getInstance").invoke(null);
        try {
            java.lang.reflect.Field id = UiAutomation.class.getDeclaredField("mConnectionId");
            id.setAccessible(true);
            type.getMethod("clearCache", int.class).invoke(client, id.getInt(automation));
        } catch (NoSuchMethodException evenOlder) {
            type.getMethod("clearCache").invoke(client);
        }
    }

    /** The XML `uiautomator dump` would write, made by the same class. `hints`, if given, gets what findHints finds. */
    private String readTree(JSONArray hints) throws Exception {
        clearCache();
        AccessibilityNodeInfo root = automation.getRootInActiveWindow();
        for (int attempt = 0; root == null && attempt < 10; attempt++) {
            SystemClock.sleep(100);
            root = automation.getRootInActiveWindow();
        }
        if (root == null) throw new Refused("no-root", "there is no active window to read");

        Class<?> globalType = Class.forName("android.hardware.display.DisplayManagerGlobal");
        Object global = globalType.getMethod("getInstance").invoke(null);
        Display display = (Display) globalType.getMethod("getRealDisplay", int.class).invoke(global, Display.DEFAULT_DISPLAY);
        Point size = new Point();
        display.getSize(size);
        Method write = Class.forName("com.android.uiautomator.core.AccessibilityNodeInfoDumper").getMethod(
                "dumpWindowToFile", AccessibilityNodeInfo.class, File.class, int.class, int.class, int.class);

        File file = new File(DIR, "dump.xml"); // in a directory only the shell user can open
        file.delete();
        try {
            write.invoke(null, root, file, display.getRotation(), size.x, size.y);
            if (hints != null) findHints(root, new Rect(0, 0, size.x, size.y), hints);
            return new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
        } finally {
            file.delete();
        }
    }

    /**
     * The nodes showing their hint (an empty field's placeholder). The dump writes it as if it were their text, so they
     * are listed beside it, each by its package, class, resource id and bounds as the dump has them.
     */
    private static void findHints(AccessibilityNodeInfo node, Rect display, JSONArray found) {
        if (node.isShowingHintText()) {
            Rect bounds = new Rect();
            node.getBoundsInScreen(bounds);
            bounds.intersect(display); // as the dump clips them
            found.put(new JSONArray().put(string(node.getPackageName())).put(string(node.getClassName()))
                    .put(string(node.getViewIdResourceName())).put(bounds.toShortString()));
        }
        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null && child.isVisibleToUser()) findHints(child, display, found); // those the dump has
        }
    }

    private static String string(CharSequence text) {
        return text == null ? "" : text.toString();
    }

    /** What a dump shows under a point: whatever a tap there could reach. */
    private static String under(String xml, int x, int y) throws Exception {
        String[] names = {"package", "class", "resource-id", "text", "content-desc", "bounds", "enabled", "clickable"};
        XmlPullParser parser = Xml.newPullParser();
        parser.setInput(new StringReader(xml));
        StringBuilder found = new StringBuilder();
        for (int event = parser.getEventType(); event != XmlPullParser.END_DOCUMENT; event = parser.next()) {
            if (event != XmlPullParser.START_TAG || !parser.getName().equals("node")) continue;
            Matcher b = BOUNDS.matcher(String.valueOf(parser.getAttributeValue(null, "bounds")));
            if (!b.matches()) continue;
            if (x < Integer.parseInt(b.group(1)) || y < Integer.parseInt(b.group(2))
                    || x >= Integer.parseInt(b.group(3)) || y >= Integer.parseInt(b.group(4))) continue;
            for (String name : names) found.append(parser.getAttributeValue(null, name)).append('\u0000');
            found.append('\n');
        }
        return found.toString();
    }

    /**
     * Tap, but only if what is under the point is still what the CLI saw and made its checks on
     * (right app, enabled, not guarded). Looking and tapping happen here, with nothing in between.
     */
    private synchronized JSONObject tap(String id, int x, int y) throws Exception {
        String before = dumps.get(id);
        if (before == null) throw new Refused("changed", "that dump is no longer held");
        if (!under(before, x, y).equals(under(readTree(null), x, y))) {
            throw new Refused("changed", "the screen changed under that point");
        }
        long down = SystemClock.uptimeMillis();
        inject(down, down, MotionEvent.ACTION_DOWN, x, y);
        inject(down, SystemClock.uptimeMillis(), MotionEvent.ACTION_UP, x, y);
        return new JSONObject();
    }

    private void inject(long down, long now, int action, int x, int y) {
        MotionEvent.PointerProperties finger = new MotionEvent.PointerProperties();
        finger.id = 0;
        finger.toolType = MotionEvent.TOOL_TYPE_FINGER;
        MotionEvent.PointerCoords at = new MotionEvent.PointerCoords();
        at.x = x;
        at.y = y;
        at.pressure = action == MotionEvent.ACTION_UP ? 0 : 1;
        at.size = 1;
        MotionEvent event = MotionEvent.obtain(down, now, action, 1, new MotionEvent.PointerProperties[] {finger},
                new MotionEvent.PointerCoords[] {at}, 0, 0, 1, 1, 0, 0, InputDevice.SOURCE_TOUCHSCREEN, 0);
        try {
            if (!automation.injectInputEvent(event, true)) throw new IllegalStateException("the touch was not accepted");
        } finally {
            event.recycle();
        }
    }

    /** Set the text of the focused field, provided it is the one the CLI means. */
    private synchronized JSONObject setText(JSONObject request) throws Exception {
        clearCache();
        AccessibilityNodeInfo field = automation.findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
        if (field == null) throw new Refused("no-focus", "no field has the focus");
        String id = request.optString("id");
        if (!request.getString("package").contentEquals(String.valueOf(field.getPackageName()))
                || !simpleName(field.getClassName()).equals(request.getString("class"))
                || (!id.isEmpty() && !id.equals(field.getViewIdResourceName()))) {
            throw new Refused("other-focus", "another element has the focus");
        }
        if (!field.isEditable()) throw new Refused("not-editable", "the focused element is not editable");
        String text = request.getString("text");
        if (request.optBoolean("append")) {
            if (field.isPassword()) throw new Refused("password", "a password cannot be read, so not appended to");
            CharSequence old = field.isShowingHintText() ? null : field.getText();
            if (old != null) text = old + text;
        }
        Bundle arguments = new Bundle();
        arguments.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text);
        if (!field.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, arguments)) {
            throw new Refused("unsupported", "the field did not accept the text");
        }
        return new JSONObject();
    }

    private static String simpleName(CharSequence className) {
        String name = String.valueOf(className);
        return name.substring(name.lastIndexOf('.') + 1);
    }

    // ---- temporary files -------------------------------------------------------

    /** Remove what was added to shared storage, from its index too. Never throws: the helper works without it. */
    private static synchronized void removeTemporaryFiles() {
        List<File> folders = new ArrayList<>();
        StringBuilder listed = new StringBuilder();
        for (String path : new String[] {PICTURES, FILES}) {
            File folder = new File(STORAGE, path);
            if (!folder.exists()) continue;
            folders.add(folder);
            if (listed.length() > 0) listed.append(" OR ");
            listed.append("relative_path LIKE '").append(path).append("/%'");
        }
        if (folders.isEmpty()) return;
        try {
            // The index, which the gallery and file picker read, deletes the files it lists. Its entries would stay for a
            // while if only the files went. One command for all folders, so that leaving waits for one only.
            java.lang.Process index = new ProcessBuilder("content", "delete", "--uri", "content://media/external/file",
                    "--where", listed.toString()).inheritIO().start();
            if (!index.waitFor(5, TimeUnit.SECONDS)) index.destroyForcibly();
        } catch (Exception e) {
            System.err.println("removing temporary files from the index failed: " + e);
        }
        for (File folder : folders) {
            delete(folder); // what the index did not list, and the folders
            System.out.println((folder.exists() ? "could not remove " : "removed ") + folder);
        }
    }

    private static void delete(File file) {
        File[] inside = Files.isSymbolicLink(file.toPath()) ? null : file.listFiles(); // a link goes, not its target
        if (inside != null) {
            for (File each : inside) delete(each);
        }
        file.delete();
    }

    // ---- leaving ---------------------------------------------------------------

    private void use(int change) {
        synchronized (events) {
            busy += change;
            lastUse = SystemClock.uptimeMillis();
        }
    }

    /**
     * When nobody has asked for anything for a while: stop the recording, and, after `limit` ms, free UI Automation for
     * other tools by leaving. It does not leave while a recording is being made.
     */
    private void watchForIdleness(long limit) {
        Thread watch = new Thread(() -> {
            while (true) {
                SystemClock.sleep(Math.min(limit, 1000));
                long quiet;
                synchronized (events) {
                    quiet = busy == 0 ? SystemClock.uptimeMillis() - lastUse : 0;
                }
                if (!stopIdleRecordings(quiet) && quiet >= limit) {
                    System.out.println("idle, leaving");
                    exit();
                }
            }
        });
        watch.setDaemon(true);
        watch.start();
    }

    /**
     * Stop each recording whose idle limit this quiet has reached. The CLI starts `screenrecord` itself, and writes the
     * limit, in seconds, in a file beside the video. During a recording, it is heard from for as long as a command runs.
     * True while one is being made.
     */
    private static boolean stopIdleRecordings(long quiet) {
        File[] limits = new File(DIR).listFiles((dir, name) -> name.startsWith("recording-") && name.endsWith(".mp4.idle"));
        boolean running = false;
        if (limits == null) return running;
        for (File limit : limits) {
            try {
                String video = limit.getPath().substring(0, limit.getPath().length() - ".idle".length());
                int pid = recorderOf(video);
                if (pid == 0) continue;
                running = true;
                long seconds = Long.parseLong(new String(Files.readAllBytes(limit.toPath()), StandardCharsets.UTF_8).trim());
                // The mark tells the CLI why it ended. Signalled once only: a second signal would end the recorder before
                // it has finished the file.
                if (quiet >= seconds * 1000 && new File(video + ".idled").createNewFile()) {
                    System.out.println("idle, stopping " + video);
                    Os.kill(pid, OsConstants.SIGINT);
                }
            } catch (Exception e) {
                System.err.println("checking a recording failed: " + e);
            }
        }
        return running;
    }

    /** The process id of the `screenrecord` writing this file, or 0. */
    private static int recorderOf(String video) {
        File[] processes = new File("/proc").listFiles();
        if (processes == null) return 0;
        for (File process : processes) {
            if (!process.getName().matches("\\d+")) continue;
            try {
                byte[] line = Files.readAllBytes(new File(process, "cmdline").toPath());
                String[] words = new String(line, StandardCharsets.UTF_8).split("\0");
                if (words[0].endsWith("screenrecord") && Arrays.asList(words).contains(video)) {
                    return Integer.parseInt(process.getName());
                }
            } catch (IOException gone) {
                // it has ended, or is another user's
            }
        }
        return 0;
    }

    private void exit() {
        leaving = true;
        removeTemporaryFiles();
        // Leave even if disconnecting hangs; Android releases the connection when the process goes.
        new Thread(() -> {
            SystemClock.sleep(2000);
            Process.killProcess(Process.myPid());
        }).start();
        try {
            UiAutomation.class.getMethod("disconnect").invoke(automation);
        } catch (Exception e) {
            System.err.println("disconnect failed: " + e);
        }
        System.exit(0);
    }
}
