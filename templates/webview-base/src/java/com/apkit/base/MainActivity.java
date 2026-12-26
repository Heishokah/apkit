package com.apkit.base;

import android.Manifest;
import android.annotation.SuppressLint;
import android.annotation.TargetApi;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.Intent;
import android.content.pm.ActivityInfo;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.text.InputType;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowInsetsController;
import android.webkit.GeolocationPermissions;
import android.webkit.JsPromptResult;
import android.webkit.JsResult;
import android.webkit.MimeTypeMap;
import android.webkit.PermissionRequest;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.Toast;
import android.window.OnBackInvokedCallback;
import android.window.OnBackInvokedDispatcher;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Contenedor WebView de apkit. Sirve assets/www/ desde un origen HTTPS virtual
 * (https://appassets.androidplatform.net) sin AndroidX.
 *
 * Contenido mixto: se mantiene el valor por defecto de Android (MIXED_CONTENT_NEVER_ALLOW con
 * targetSdk 21+), así que los recursos http:// quedan bloqueados dentro del origen virtual https://.
 *
 * No hay DownloadListener: DownloadManager no puede leer el origen virtual ni URLs blob:/data:,
 * por lo que &lt;a download&gt; con archivos locales necesitaría un puente JavaScript.
 */
public class MainActivity extends Activity {
    private static final String HOST = "appassets.androidplatform.net";
    private static final String START_URL = "https://" + HOST + "/index.html";

    private static final int REQ_FILE = 1001;
    private static final int REQ_MEDIA = 1002;
    private static final int REQ_GEO = 1003;

    private FrameLayout root;
    private WebView web;

    // Referencias pendientes: se cancelan en onDestroy para no filtrar memoria ni dejar el WebView colgado.
    private ValueCallback<Uri[]> filePathCallback;
    private PermissionRequest pendingMediaRequest;
    private GeolocationPermissions.Callback pendingGeoCallback;
    private String pendingGeoOrigin;
    private AlertDialog jsDialog;
    private Object backCallback; // OnBackInvokedCallback (API 33+); Object para no cargar la clase en APIs antiguas
    private Set<String> declaredPermissions;

    // Vídeo a pantalla completa (onShowCustomView).
    private View customView;
    private WebChromeClient.CustomViewCallback customViewCallback;
    private int savedOrientation;
    private int savedSystemUi;

    @SuppressLint("SetJavaScriptEnabled")
    @SuppressWarnings("deprecation")
    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        web = new WebView(this);
        root = new FrameLayout(this);
        root.addView(web, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(root);

        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setSupportMultipleWindows(false);

        web.setWebViewClient(new AppClient());
        web.setWebChromeClient(new AppChromeClient());

        if (state == null || web.restoreState(state) == null) {
            web.loadUrl(START_URL);
        }
        applyStatusBarContrast();
    }

    // ---------------------------------------------------------------- origen virtual HTTPS

    private final class AppClient extends WebViewClient {
        @Override
        public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            Uri url = request.getUrl();
            if (url != null && isOwnUri(url)) {
                return serveAsset(url, request);
            }
            return null; // hosts externos: carga normal (CDN, APIs, imágenes https)
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            // Este método existe desde API 24; en 21-23 solo llega la variante con String.
            return handleNavigation(request.getUrl(), request.isForMainFrame(), request.hasGesture());
        }

        @SuppressWarnings("deprecation")
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, String url) {
            return handleNavigation(url == null ? null : Uri.parse(url), true, true);
        }

        @Override
        public void doUpdateVisitedHistory(WebView view, String url, boolean isReload) {
            updateBackCallback();
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            updateBackCallback();
        }
    }

    private static boolean isOwnUri(Uri uri) {
        int port = uri.getPort();
        return "https".equalsIgnoreCase(uri.getScheme()) && HOST.equalsIgnoreCase(uri.getHost())
                && (port == -1 || port == 443);
    }

    private static boolean isOwnOrigin(String origin) {
        return origin != null && isOwnUri(Uri.parse(origin));
    }

    private WebResourceResponse serveAsset(Uri uri, WebResourceRequest request) {
        // getPathSegments() ya viene sin query ni fragmento y decodificado.
        List<String> segments = uri.getPathSegments();
        StringBuilder rel = new StringBuilder();
        for (String segment : segments) {
            if (segment.equals("..") || segment.equals(".") || segment.indexOf('/') >= 0
                    || segment.indexOf('\\') >= 0 || segment.indexOf('\0') >= 0) {
                return errorResponse(403, "Forbidden");
            }
            if (rel.length() > 0) {
                rel.append('/');
            }
            rel.append(segment);
        }
        String path = uri.getPath();
        boolean directory = path == null || path.isEmpty() || path.endsWith("/");
        if (rel.length() == 0) {
            rel.append("index.html");
        } else if (directory) {
            rel.append("/index.html");
        }

        String name = rel.toString();
        InputStream stream = openAsset(name);
        if (stream == null && !directory) {
            name = name + "/index.html"; // /carpeta (también "v1.0") -> /carpeta/index.html
            stream = openAsset(name);
            if (stream != null && wantsHtml(request)) {
                try {
                    stream.close();
                } catch (IOException ignored) {
                    // no se va a leer
                }
                return slashRedirect();
            }
        }
        if (stream == null) {
            return errorResponse(404, "Not Found");
        }
        String mime = mimeFor(name);
        return new WebResourceResponse(mime, isText(mime) ? "UTF-8" : null, stream);
    }

    private static boolean wantsHtml(WebResourceRequest request) {
        if (request == null) {
            return false;
        }
        Map<String, String> headers = request.getRequestHeaders();
        if (headers == null) {
            return false;
        }
        for (Map.Entry<String, String> header : headers.entrySet()) {
            if ("accept".equalsIgnoreCase(header.getKey())) {
                String value = header.getValue();
                return value != null && value.toLowerCase(Locale.ROOT).contains("text/html");
            }
        }
        return false;
    }

    /**
     * shouldInterceptRequest no puede devolver un 3xx: la barra final se añade desde la propia página,
     * conservando query y hash, para que "app.js" se resuelva contra /carpeta/ y no contra /.
     * Dentro de un iframe con sandbox sin allow-scripts el script no se ejecuta y queda en blanco.
     */
    private static WebResourceResponse slashRedirect() {
        String html = "<!doctype html><meta charset=\"utf-8\"><script>"
                + "location.replace(location.origin+location.pathname+'/'+location.search+location.hash)"
                + "</script>";
        return new WebResourceResponse("text/html", "UTF-8",
                new ByteArrayInputStream(html.getBytes(StandardCharsets.UTF_8)));
    }

    private InputStream openAsset(String name) {
        try {
            return getAssets().open("www/" + name);
        } catch (IOException e) {
            return null;
        }
    }

    private static WebResourceResponse errorResponse(int code, String reason) {
        return new WebResourceResponse("text/plain", "UTF-8", code, reason,
                new HashMap<String, String>(), new ByteArrayInputStream(reason.getBytes(StandardCharsets.UTF_8)));
    }

    private static boolean isText(String mime) {
        return mime.startsWith("text/") || mime.equals("application/json") || mime.equals("application/xml")
                || mime.equals("application/manifest+json") || mime.equals("image/svg+xml");
    }

    private static String mimeFor(String name) {
        int dot = name.lastIndexOf('.');
        String ext = dot > name.lastIndexOf('/') ? name.substring(dot + 1).toLowerCase(Locale.ROOT) : "";
        switch (ext) {
            case "html":
            case "htm":
                return "text/html";
            case "js":
            case "mjs":
                return "text/javascript";
            case "css":
                return "text/css";
            case "json":
            case "map":
                return "application/json";
            case "webmanifest":
                return "application/manifest+json";
            case "txt":
                return "text/plain";
            case "xml":
                return "application/xml";
            case "png":
                return "image/png";
            case "jpg":
            case "jpeg":
                return "image/jpeg";
            case "gif":
                return "image/gif";
            case "svg":
                return "image/svg+xml";
            case "webp":
                return "image/webp";
            case "avif":
                return "image/avif";
            case "ico":
                return "image/x-icon";
            case "woff":
                return "font/woff";
            case "woff2":
                return "font/woff2";
            case "ttf":
                return "font/ttf";
            case "otf":
                return "font/otf";
            case "wasm":
                return "application/wasm";
            case "pdf":
                return "application/pdf";
            case "mp3":
                return "audio/mpeg";
            case "wav":
                return "audio/wav";
            case "ogg":
                return "audio/ogg";
            case "mp4":
                return "video/mp4";
            case "webm":
                return "video/webm";
            default:
                String guess = ext.isEmpty() ? null : MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
                return guess != null ? guess : "application/octet-stream";
        }
    }

    /** Devuelve true si la navegación se gestiona fuera del WebView (o se bloquea). */
    private boolean handleNavigation(Uri uri, boolean mainFrame, boolean gesture) {
        if (uri == null) {
            return true;
        }
        if (isOwnUri(uri)) {
            return false;
        }
        String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
        if (scheme.equals("about") || scheme.equals("blob") || scheme.equals("data")) {
            return false;
        }
        if (scheme.equals("file") || scheme.equals("content") || scheme.equals("javascript")) {
            return true; // nunca se abren desde una página
        }
        if (!mainFrame) {
            if (scheme.equals("http") || scheme.equals("https")) {
                return false; // el iframe navega dentro de su propio marco
            }
            if (!gesture) {
                return true; // una redirección automática de un iframe no saca de la app
            }
        }
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri));
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, "No hay ninguna app para abrir este enlace.", Toast.LENGTH_SHORT).show();
        } catch (SecurityException e) {
            Toast.makeText(this, "No se pudo abrir este enlace.", Toast.LENGTH_SHORT).show();
        }
        return true;
    }

    // ---------------------------------------------------------------- WebChromeClient

    private final class AppChromeClient extends WebChromeClient {
        @Override
        public void onShowCustomView(View view, CustomViewCallback callback) {
            showCustomView(view, callback);
        }

        @Override
        public void onHideCustomView() {
            hideCustomView();
        }

        @Override
        public boolean onJsAlert(WebView view, String url, String message, JsResult result) {
            showJsDialog(message, null, false, result, null);
            return true;
        }

        @Override
        public boolean onJsConfirm(WebView view, String url, String message, JsResult result) {
            showJsDialog(message, null, true, result, null);
            return true;
        }

        @Override
        public boolean onJsPrompt(WebView view, String url, String message, String defaultValue,
                                  JsPromptResult result) {
            showJsDialog(message, defaultValue == null ? "" : defaultValue, true, result, result);
            return true;
        }

        @Override
        public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                         FileChooserParams params) {
            cancelFileChooser();
            filePathCallback = callback;
            try {
                startActivityForResult(buildChooserIntent(params), REQ_FILE);
            } catch (ActivityNotFoundException | SecurityException e) {
                cancelFileChooser();
            }
            return true;
        }

        @Override
        public void onPermissionRequest(PermissionRequest request) {
            handleMediaRequest(request);
        }

        @Override
        public void onPermissionRequestCanceled(PermissionRequest request) {
            if (request == pendingMediaRequest) {
                pendingMediaRequest = null;
            }
        }

        @Override
        public void onGeolocationPermissionsShowPrompt(String origin, GeolocationPermissions.Callback callback) {
            handleGeolocationRequest(origin, callback);
        }

        @Override
        public void onGeolocationPermissionsHidePrompt() {
            pendingGeoCallback = null;
            pendingGeoOrigin = null;
        }
    }

    // ---------------------------------------------------------------- diálogos JS

    private void showJsDialog(String message, String promptDefault, boolean withCancel,
                              final JsResult result, final JsPromptResult prompt) {
        if (isFinishing() || isDestroyed()) {
            result.cancel();
            return;
        }
        dismissJsDialog();

        final boolean[] finished = new boolean[1];
        final boolean[] accepted = new boolean[1];
        final EditText input;
        AlertDialog.Builder builder = new AlertDialog.Builder(this).setMessage(message);
        if (prompt != null) {
            input = new EditText(this);
            input.setInputType(InputType.TYPE_CLASS_TEXT);
            input.setText(promptDefault);
            input.setSelectAllOnFocus(true);
            builder.setView(input);
        } else {
            input = null;
        }

        final Runnable complete = new Runnable() {
            @Override
            public void run() {
                if (finished[0]) {
                    return; // JsResult solo admite una respuesta
                }
                finished[0] = true;
                if (!accepted[0]) {
                    result.cancel();
                } else if (prompt != null) {
                    prompt.confirm(input.getText().toString());
                } else {
                    result.confirm();
                }
            }
        };

        builder.setPositiveButton(android.R.string.ok, (dialog, which) -> accepted[0] = true);
        if (withCancel) {
            builder.setNegativeButton(android.R.string.cancel, (dialog, which) -> accepted[0] = false);
        }
        builder.setOnCancelListener(dialog -> {
            accepted[0] = false;
            complete.run();
        });
        builder.setOnDismissListener(dialog -> {
            complete.run();
            if (jsDialog == dialog) {
                jsDialog = null;
            }
        });
        jsDialog = builder.create();
        jsDialog.show();
    }

    private void dismissJsDialog() {
        AlertDialog dialog = jsDialog;
        jsDialog = null;
        if (dialog != null && dialog.isShowing()) {
            dialog.cancel(); // dispara OnCancelListener -> result.cancel()
        }
    }

    // ---------------------------------------------------------------- <input type="file">

    private Intent buildChooserIntent(WebChromeClient.FileChooserParams params) {
        List<String> types = new ArrayList<>();
        String[] accept = params.getAcceptTypes();
        if (accept != null) {
            for (String raw : accept) {
                for (String part : (raw == null ? "" : raw).split(",")) {
                    String type = part.trim().toLowerCase(Locale.ROOT);
                    if (type.startsWith(".")) {
                        type = MimeTypeMap.getSingleton().getMimeTypeFromExtension(type.substring(1));
                    }
                    if (type != null && type.contains("/") && !types.contains(type)) {
                        types.add(type);
                    }
                }
            }
        }
        Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType(types.size() == 1 ? types.get(0) : "*/*");
        if (types.size() > 1) {
            intent.putExtra(Intent.EXTRA_MIME_TYPES, types.toArray(new String[0]));
        }
        if (params.getMode() == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE) {
            intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
        }
        return intent;
    }

    private void cancelFileChooser() {
        ValueCallback<Uri[]> callback = filePathCallback;
        filePathCallback = null;
        if (callback != null) {
            callback.onReceiveValue(null);
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode != REQ_FILE) {
            super.onActivityResult(requestCode, resultCode, data);
            return;
        }
        ValueCallback<Uri[]> callback = filePathCallback;
        filePathCallback = null;
        if (callback == null) {
            return;
        }
        // FileChooserParams.parseResult solo mira getData(): la selección múltiple llega en ClipData.
        Uri[] uris = null;
        if (resultCode == RESULT_OK && data != null) {
            ClipData clip = data.getClipData();
            if (clip != null && clip.getItemCount() > 0) {
                List<Uri> found = new ArrayList<>();
                for (int k = 0; k < clip.getItemCount(); k++) {
                    Uri item = clip.getItemAt(k).getUri();
                    if (item != null) {
                        found.add(item);
                    }
                }
                if (!found.isEmpty()) {
                    uris = found.toArray(new Uri[0]);
                }
            } else if (data.getData() != null) {
                uris = new Uri[]{data.getData()};
            }
        }
        callback.onReceiveValue(uris);
    }

    // ---------------------------------------------------------------- permisos de cámara, micrófono y ubicación

    private boolean isDeclared(String permission) {
        if (declaredPermissions == null) {
            declaredPermissions = new HashSet<>();
            try {
                PackageInfo info = getPackageManager().getPackageInfo(getPackageName(),
                        PackageManager.GET_PERMISSIONS);
                if (info.requestedPermissions != null) {
                    for (String p : info.requestedPermissions) {
                        declaredPermissions.add(p);
                    }
                }
            } catch (PackageManager.NameNotFoundException ignored) {
                // sin permisos declarados
            }
        }
        return declaredPermissions.contains(permission);
    }

    private boolean isGranted(String permission) {
        return getPackageManager().checkPermission(permission, getPackageName())
                == PackageManager.PERMISSION_GRANTED;
    }

    private static String androidPermissionFor(String webResource) {
        if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(webResource)) {
            return Manifest.permission.CAMERA;
        }
        if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(webResource)) {
            return Manifest.permission.RECORD_AUDIO;
        }
        return null;
    }

    private void handleMediaRequest(PermissionRequest request) {
        if (!isOwnOrigin(request.getOrigin() == null ? null : request.getOrigin().toString())) {
            request.deny();
            return;
        }
        denyPendingMedia(); // una sola solicitud pendiente a la vez

        List<String> resources = new ArrayList<>();
        List<String> missing = new ArrayList<>();
        for (String resource : request.getResources()) {
            String permission = androidPermissionFor(resource);
            if (permission == null || !isDeclared(permission)) {
                continue; // recurso no soportado o permiso no declarado en el manifiesto
            }
            resources.add(resource);
            if (!isGranted(permission)) {
                missing.add(permission);
            }
        }
        if (resources.isEmpty()) {
            request.deny();
        } else if (missing.isEmpty()) {
            request.grant(resources.toArray(new String[0]));
        } else if (Build.VERSION.SDK_INT >= 23) {
            pendingMediaRequest = request;
            requestPermissions(missing.toArray(new String[0]), REQ_MEDIA);
        } else {
            request.deny();
        }
    }

    private void denyPendingMedia() {
        PermissionRequest request = pendingMediaRequest;
        pendingMediaRequest = null;
        if (request != null) {
            request.deny();
        }
    }

    private void handleGeolocationRequest(String origin, GeolocationPermissions.Callback callback) {
        boolean usable = isOwnOrigin(origin) && (isDeclared(Manifest.permission.ACCESS_FINE_LOCATION)
                || isDeclared(Manifest.permission.ACCESS_COARSE_LOCATION));
        if (!usable) {
            callback.invoke(origin, false, false);
            return;
        }
        if (isGranted(Manifest.permission.ACCESS_FINE_LOCATION)
                || isGranted(Manifest.permission.ACCESS_COARSE_LOCATION)) {
            callback.invoke(origin, true, false);
            return;
        }
        if (Build.VERSION.SDK_INT < 23) {
            callback.invoke(origin, false, false);
            return;
        }
        cancelPendingGeolocation();
        pendingGeoOrigin = origin;
        pendingGeoCallback = callback;
        // Android 12+ exige pedir COARSE junto a FINE.
        requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION,
                Manifest.permission.ACCESS_COARSE_LOCATION}, REQ_GEO);
    }

    private void cancelPendingGeolocation() {
        GeolocationPermissions.Callback callback = pendingGeoCallback;
        String origin = pendingGeoOrigin;
        pendingGeoCallback = null;
        pendingGeoOrigin = null;
        if (callback != null) {
            callback.invoke(origin, false, false);
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(requestCode, permissions, results);
        if (requestCode == REQ_MEDIA) {
            PermissionRequest request = pendingMediaRequest;
            pendingMediaRequest = null;
            if (request == null) {
                return;
            }
            List<String> granted = new ArrayList<>();
            for (String resource : request.getResources()) {
                String permission = androidPermissionFor(resource);
                if (permission != null && isDeclared(permission) && isGranted(permission)) {
                    granted.add(resource);
                }
            }
            if (granted.isEmpty()) {
                request.deny();
            } else {
                request.grant(granted.toArray(new String[0]));
            }
        } else if (requestCode == REQ_GEO) {
            GeolocationPermissions.Callback callback = pendingGeoCallback;
            String origin = pendingGeoOrigin;
            pendingGeoCallback = null;
            pendingGeoOrigin = null;
            if (callback == null) {
                return;
            }
            boolean granted = false;
            for (int result : results) {
                granted |= result == PackageManager.PERMISSION_GRANTED;
            }
            callback.invoke(origin, granted, false);
        }
    }

    // ---------------------------------------------------------------- barra de estado

    private static double channel(int value) {
        double c = value / 255.0;
        return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    }

    private static double luminance(int color) {
        return 0.2126 * channel((color >> 16) & 0xFF)
                + 0.7152 * channel((color >> 8) & 0xFF)
                + 0.0722 * channel(color & 0xFF);
    }

    /** true si el negro contrasta más que el blanco sobre ese color (WCAG). */
    private static boolean prefersDarkIcons(int color) {
        double l = luminance(color);
        return (l + 0.05) / 0.05 > 1.05 / (l + 0.05);
    }

    /** API 21-22 no tiene iconos oscuros: se oscurece la barra hasta que los blancos se lean. */
    private static int darkenForLightIcons(int color) {
        while (prefersDarkIcons(color)) {
            color = (color & 0xFF000000)
                    | (((color >> 16) & 0xFF) * 4 / 5 << 16)
                    | (((color >> 8) & 0xFF) * 4 / 5 << 8)
                    | ((color & 0xFF) * 4 / 5);
        }
        return color;
    }

    /** Elige los iconos con más contraste sobre el color real de la barra. */
    private void applyStatusBarContrast() {
        if (Build.VERSION.SDK_INT < 23) {
            Window bar = getWindow();
            bar.setStatusBarColor(darkenForLightIcons(bar.getStatusBarColor()));
            return;
        }
        Window window = getWindow();
        boolean light = prefersDarkIcons(window.getStatusBarColor());
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController controller = window.getInsetsController();
            if (controller != null) {
                controller.setSystemBarsAppearance(
                        light ? WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS : 0,
                        WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS);
            }
        } else {
            applyLegacyStatusBarFlag(window, light);
        }
    }

    @SuppressWarnings("deprecation")
    private static void applyLegacyStatusBarFlag(Window window, boolean light) {
        View decor = window.getDecorView();
        int flags = decor.getSystemUiVisibility();
        decor.setSystemUiVisibility(light
                ? flags | View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
                : flags & ~View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
    }

    // ---------------------------------------------------------------- botón Atrás y ciclo de vida

    /** API 33+: el callback solo existe mientras el WebView tenga historial. */
    @SuppressWarnings("deprecation")
    private void showCustomView(View view, WebChromeClient.CustomViewCallback callback) {
        if (view == null || customView != null || root == null) {
            if (callback != null) {
                callback.onCustomViewHidden();
            }
            return;
        }
        customView = view;
        customViewCallback = callback;
        savedOrientation = getRequestedOrientation();
        View decor = getWindow().getDecorView();
        savedSystemUi = decor.getSystemUiVisibility();
        view.setBackgroundColor(0xFF000000);
        root.addView(view, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        web.setVisibility(View.INVISIBLE);
        setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_FULL_USER);
        applyImmersiveFullscreen();
        updateBackCallback();
    }

    @SuppressWarnings("deprecation")
    private void applyImmersiveFullscreen() {
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_FULLSCREEN
                | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY);
    }

    @SuppressWarnings("deprecation")
    private void hideCustomView() {
        if (customView == null) {
            return;
        }
        root.removeView(customView);
        customView = null;
        web.setVisibility(View.VISIBLE);
        setRequestedOrientation(savedOrientation);
        getWindow().getDecorView().setSystemUiVisibility(savedSystemUi);
        applyStatusBarContrast();
        WebChromeClient.CustomViewCallback callback = customViewCallback;
        customViewCallback = null;
        if (callback != null) {
            callback.onCustomViewHidden();
        }
        updateBackCallback();
    }

    private void updateBackCallback() {
        if (Build.VERSION.SDK_INT < 33 || web == null) {
            return;
        }
        boolean needed = customView != null || web.canGoBack();
        if (needed && backCallback == null) {
            backCallback = Back33.register(this);
        } else if (!needed && backCallback != null) {
            Back33.unregister(this, backCallback);
            backCallback = null;
        }
    }

    private void handleBackInvoked() {
        if (customView != null) {
            hideCustomView();
        } else if (web != null && web.canGoBack()) {
            web.goBack();
        } else {
            if (backCallback != null) {
                Back33.unregister(this, backCallback);
                backCallback = null;
            }
            finish();
        }
    }

    @TargetApi(33)
    private static final class Back33 {
        static Object register(final MainActivity activity) {
            OnBackInvokedCallback callback = new OnBackInvokedCallback() {
                @Override
                public void onBackInvoked() {
                    activity.handleBackInvoked();
                }
            };
            activity.getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, callback);
            return callback;
        }

        static void unregister(MainActivity activity, Object callback) {
            activity.getOnBackInvokedDispatcher().unregisterOnBackInvokedCallback(
                    (OnBackInvokedCallback) callback);
        }
    }

    @SuppressWarnings("deprecation")
    @Override
    public void onBackPressed() {
        // API 21-32 (en API 33+ con enableOnBackInvokedCallback no se invoca).
        if (customView != null) {
            hideCustomView();
        } else if (web != null && web.canGoBack()) {
            web.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        if (web != null) {
            web.saveState(out);
        }
    }

    @Override
    protected void onPause() {
        if (web != null) {
            web.onPause();
        }
        super.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) {
            web.onResume();
        }
        if (customView != null) {
            applyImmersiveFullscreen();
        } else {
            applyStatusBarContrast();
        }
        updateBackCallback();
    }

    @Override
    protected void onDestroy() {
        dismissJsDialog();
        cancelFileChooser();
        denyPendingMedia();
        cancelPendingGeolocation();
        hideCustomView();
        if (backCallback != null && Build.VERSION.SDK_INT >= 33) {
            Back33.unregister(this, backCallback);
        }
        backCallback = null;
        if (web != null) {
            ViewGroup parent = (ViewGroup) web.getParent();
            if (parent != null) {
                parent.removeView(web);
            }
            web.stopLoading();
            web.setWebChromeClient(null);
            web.setWebViewClient(new WebViewClient());
            web.destroy();
            web = null;
        }
        root = null;
        declaredPermissions = null;
        super.onDestroy();
    }
}
