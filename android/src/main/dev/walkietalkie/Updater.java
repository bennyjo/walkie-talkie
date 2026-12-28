package dev.walkietalkie;

import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.util.HashSet;
import java.util.Set;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * Android's side of UpdateFlow: reads the downloaded file, and installs it with PackageInstaller. One for
 * the whole app, because an install outlives a screen. Everything but the file work is on the main thread.
 */
final class Updater implements UpdateFlow.Phone {
    private static final String TAG = "walkie";
    private static Updater only;

    final UpdateFlow flow;
    final String version; // this app's own
    private final Context context;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final UpdateFlow.App own;
    private final UpdateLink links = new UpdateLink();
    private GatewayLink link;
    private int session = -1;   // the install Android is working on
    private Intent prompt;      // Android's own prompt, until the screen shows it

    static Updater get(Context context) {
        if (only == null) only = new Updater(context.getApplicationContext());
        return only;
    }

    private Updater(Context context) {
        this.context = context;
        String name = "";
        UpdateFlow.App me = null;
        try {
            PackageInfo info = context.getPackageManager().getPackageInfo(context.getPackageName(),
                    PackageManager.PackageInfoFlags.of(PackageManager.GET_SIGNING_CERTIFICATES));
            name = String.valueOf(info.versionName);
            me = app(info);
        } catch (PackageManager.NameNotFoundException e) {
            Log.e(TAG, "this app isn't installed", e);
        }
        version = name;
        own = me;
        flow = new UpdateFlow(this, me == null ? Long.MAX_VALUE : me.code);
    }

    /** The list's connection, which an update comes over. */
    void use(GatewayLink link) {
        this.link = link;
        links.use(link);
    }

    /** That connection has closed. An old screen's doesn't count once a new screen has its own. */
    void drop(GatewayLink closed) {
        if (link != closed) return;
        link = null;
        links.use(null);
        flow.lost();
    }

    /**
     * The connection reported itself gone. An old screen's doesn't count once a new screen has its own,
     * or the two keep resetting the download. The link stays: this same connection reconnects.
     */
    void lost(GatewayLink closed) {
        links.lost(closed, flow::lost);
    }

    void offered(JSONObject message) {
        flow.offered(UpdateFlow.Offer.of(message.optLong("code"), message.optString("name"),
                message.optLong("size"), message.optString("sha256")));
    }

    /** Android's own prompt, once. */
    Intent takePrompt() {
        Intent taken = prompt;
        prompt = null;
        return taken;
    }

    @Override public boolean onCall() {
        return TalkService.status.running;
    }

    @Override public boolean automatic() {
        return TalkService.automaticUpdates(context);
    }

    @Override public boolean mayInstall() {
        return context.getPackageManager().canRequestPackageInstalls();
    }

    @Override public void request(long at) {
        if (link == null) return;
        try {
            link.sendControl(new JSONObject().put("t", "update-get").put("at", at));
        } catch (JSONException e) {
            throw new AssertionError(e); // a number always fits
        }
    }

    @Override public void install(UpdateFlow.Offer offer, byte[] apk) {
        new Thread(() -> {
            String problem;
            int prepared = -1;
            try {
                problem = UpdateFlow.refusal(offer, read(apk), own);
                if (problem == null) prepared = prepare(apk);
            } catch (IOException | RuntimeException e) {
                Log.e(TAG, "couldn't prepare the update", e);
                problem = "The phone couldn't prepare the update. Check that it has free space, then tap to try again.";
            }
            String refused = problem;
            int ready = prepared;
            main.post(() -> {
                if (refused != null) flow.failed(refused);
                else commit(ready);
            });
        }, "walkie-update").start();
    }

    @Override public void abandon() {
        prompt = null;
        abandon(session);
        session = -1;
    }

    private void abandon(int id) {
        try {
            context.getPackageManager().getPackageInstaller().abandonSession(id);
        } catch (RuntimeException e) {
            Log.i(TAG, "that install was already over");
        }
    }

    /** What the file holds, or null if Android can't read it as an app. Android reads only from a file. */
    private UpdateFlow.App read(byte[] apk) throws IOException {
        File file = new File(context.getCacheDir(), "update.apk");
        try {
            try (OutputStream out = new FileOutputStream(file)) {
                out.write(apk);
            }
            PackageInfo info = context.getPackageManager().getPackageArchiveInfo(file.getPath(),
                    PackageManager.PackageInfoFlags.of(PackageManager.GET_SIGNING_CERTIFICATES));
            return info == null ? null : app(info);
        } finally {
            if (!file.delete()) Log.i(TAG, "couldn't delete the update's file");
        }
    }

    private static UpdateFlow.App app(PackageInfo info) {
        Set<String> signers = new HashSet<>();
        if (info.signingInfo != null && info.signingInfo.getApkContentsSigners() != null) {
            for (Signature signer : info.signingInfo.getApkContentsSigners()) {
                signers.add(UpdateFlow.sha256(signer.toByteArray()));
            }
        }
        return new UpdateFlow.App(info.packageName, info.getLongVersionCode(), signers);
    }

    /** Hands Android the bytes that were checked. Nothing is installed yet. */
    private int prepare(byte[] apk) throws IOException {
        PackageInstaller installer = context.getPackageManager().getPackageInstaller();
        for (PackageInstaller.SessionInfo old : installer.getMySessions()) abandon(old.getSessionId());
        PackageInstaller.SessionParams params =
                new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        params.setAppPackageName(context.getPackageName());
        params.setSize(apk.length);
        params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
        int id = installer.createSession(params);
        try (PackageInstaller.Session open = installer.openSession(id);
                OutputStream out = open.openWrite("app", 0, apk.length)) {
            out.write(apk);
            open.fsync(out);
        }
        return id;
    }

    private void commit(int id) {
        if (!flow.mayCommit()) {
            abandon(id);
            return;
        }
        session = id;
        // Mutable, because Android adds its answer to it. It names this app's own receiver, so nothing else gets it.
        PendingIntent result = PendingIntent.getBroadcast(context, id, new Intent(context, Result.class),
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_MUTABLE);
        try (PackageInstaller.Session open = context.getPackageManager().getPackageInstaller().openSession(id)) {
            open.commit(result.getIntentSender());
        } catch (IOException | RuntimeException e) {
            Log.e(TAG, "couldn't install the update", e);
            flow.failed("Android didn't take the update. Tap to try again.");
        }
    }

    /** Android's answer. A success closes the app, so it rarely gets here. */
    public static final class Result extends BroadcastReceiver {
        @Override public void onReceive(Context context, Intent intent) {
            Updater updater = get(context);
            if (intent.getIntExtra(PackageInstaller.EXTRA_SESSION_ID, -1) != updater.session) return;
            int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
            Log.i(TAG, "update: status " + status + ", " + intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE));
            if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                updater.prompt = intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent.class);
                updater.flow.prompted();
            } else if (status != PackageInstaller.STATUS_SUCCESS) {
                updater.session = -1;
                updater.flow.failed(failure(status));
            }
        }
    }

    private static String failure(int status) {
        switch (status) {
            case PackageInstaller.STATUS_FAILURE_ABORTED:
                return "The update was cancelled. Tap to try again.";
            case PackageInstaller.STATUS_FAILURE_BLOCKED:
                return "Android blocked the update. Check the phone's security settings.";
            case PackageInstaller.STATUS_FAILURE_STORAGE:
                return "There's no room for the update. Free some space, then tap to try again.";
            case PackageInstaller.STATUS_FAILURE_CONFLICT:
            case PackageInstaller.STATUS_FAILURE_INCOMPATIBLE:
            case PackageInstaller.STATUS_FAILURE_INVALID:
                return "Android refused the update, so this version stays. Build it again on the Mac.";
            default:
                return "Android couldn't install the update. Tap to try again.";
        }
    }
}
