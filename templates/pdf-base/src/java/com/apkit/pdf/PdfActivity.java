package com.apkit.pdf;

import android.annotation.TargetApi;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.content.pm.PackageInfo;
import android.content.res.Configuration;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ColorMatrixColorFilter;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.graphics.pdf.PdfRenderer;
import android.os.Build;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.text.InputType;
import android.text.TextUtils;
import android.util.LruCache;
import android.view.GestureDetector;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.ScaleGestureDetector;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowInsetsController;
import android.widget.AbsListView;
import android.widget.BaseAdapter;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.GridView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.OverScroller;
import android.widget.TextView;
import android.window.OnBackInvokedCallback;
import android.window.OnBackInvokedDispatcher;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Lector PDF offline con android.graphics.pdf.PdfRenderer (sin librerías externas).
 * PdfRenderer no es seguro entre hilos: solo se usa dentro de "worker" (un único hilo).
 *
 * La inversión de colores se aplica al dibujar, sobre la página ya rasterizada (imágenes incluidas);
 * los bitmaps no se modifican.
 */
public class PdfActivity extends Activity {
    private static final float MIN_ZOOM = 1f;
    private static final float MAX_ZOOM = 4f;
    private static final int MAX_SIDE = 4096;
    private static final float DOUBLE_TAP_ZOOM = 2f;
    // Inversión de páginas: el índice es la opción del diálogo y MODE_NAMES[i] lo que se guarda.
    private static final String[] MODE_NAMES = {"AUTO", "ON", "OFF"};
    private static final String[] MODE_LABELS = {"Automático", "Invertir páginas", "Papel original"};
    private static final int MODE_AUTO = 0;
    private static final int MODE_ON = 1;
    private static final int MODE_OFF = 2;

    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private PdfRenderer renderer;          // solo en worker
    private ParcelFileDescriptor file;     // solo en worker
    private volatile boolean destroyed;
    private volatile int ticket;           // descarta renderizados obsoletos

    private int pageCount;
    private int page;
    private float zoom = 1f;
    private boolean dark;
    private int invertMode;
    private boolean sections;
    private final List<Bookmark> bookmarks = new ArrayList<>();
    private JSONArray rawBookmarks;

    private FrameLayout root;
    private LinearLayout column;
    private LinearLayout topBar;
    private LinearLayout bottomBar;
    private PageView pageView;
    private TextView indicator;
    private TextView message;
    private TextView indexButton;
    private TextView themeButton;
    private TextView invertButton;
    private final List<TextView> navButtons = new ArrayList<>();
    private volatile View drawer;
    private AlertDialog dialog;
    private Object backCallback; // OnBackInvokedCallback (API 33+)
    private LruCache<Integer, Bitmap> thumbs;
    // Página que pide cada celda: el worker consulta este mapa en lugar de tocar la vista.
    private final Map<ImageView, Integer> wantedThumbs = new ConcurrentHashMap<>();

    private static final class Bookmark {
        final String title;
        final int page;

        Bookmark(String title, int page) {
            this.title = title;
            this.page = page;
        }
    }

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        SharedPreferences prefs = getSharedPreferences("apkit_pdf", MODE_PRIVATE);
        boolean systemDark = (getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK)
                == Configuration.UI_MODE_NIGHT_YES;
        dark = prefs.getBoolean("dark", systemDark);
        invertMode = readInvertMode(prefs);
        if (state != null) {
            page = state.getInt("page", 0);
            zoom = state.getFloat("zoom", 1f);
        } else {
            page = prefs.getInt("page", 0);
        }
        int cacheKb = (int) Math.min(Runtime.getRuntime().maxMemory() / 1024 / 16, 16 * 1024);
        thumbs = new LruCache<Integer, Bitmap>(cacheKb) {
            @Override
            protected int sizeOf(Integer key, Bitmap value) {
                return value.getByteCount() / 1024;
            }
        };
        readConfig();
        buildUi();
        applyTheme();
        applyStatusBarContrast();
        showMessage("Abriendo documento…");
        openDocument();
    }

    @Override
    public void onConfigurationChanged(Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        SharedPreferences prefs = getSharedPreferences("apkit_pdf", MODE_PRIVATE);
        if (!prefs.contains("dark")) {
            boolean wasDark = dark;
            dark = (newConfig.uiMode & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
            if (dark != wasDark) {
                applyTheme();
                applyStatusBarContrast();
                if (drawer != null) {
                    closeDrawer(); // el panel toma sus colores al crearse
                    openDrawer();
                }
            }
        }
    }

    // ---------------------------------------------------------------- inversión de páginas

    /** Lee el modo guardado; migra el booleano antiguo "invertPages" si existe. */
    private static int readInvertMode(SharedPreferences prefs) {
        String saved = prefs.getString("invertMode", null);
        if (saved == null && prefs.contains("invertPages")) {
            saved = prefs.getBoolean("invertPages", false) ? MODE_NAMES[MODE_ON] : MODE_NAMES[MODE_OFF];
            prefs.edit().putString("invertMode", saved).remove("invertPages").apply();
        }
        for (int i = 0; i < MODE_NAMES.length; i++) {
            if (MODE_NAMES[i].equals(saved)) {
                return i;
            }
        }
        return MODE_AUTO;
    }

    private ColorMatrixColorFilter pageFilter() {
        boolean invert = invertMode == MODE_ON || (invertMode == MODE_AUTO && dark);
        return invert ? new ColorMatrixColorFilter(new float[]{
                -0.88f, 0, 0, 0, 242,
                0, -0.88f, 0, 0, 242,
                0, 0, -0.88f, 0, 248,
                0, 0, 0, 1, 0}) : null;
    }

    private void askInvertMode() {
        if (isFinishing() || isDestroyed()) {
            return;
        }
        if (dialog != null) {
            dialog.dismiss();
        }
        final AlertDialog shown = new AlertDialog.Builder(this, dialogTheme())
                .setTitle("Color de las páginas")
                .setSingleChoiceItems(MODE_LABELS, invertMode, (d, which) -> {
                    invertMode = which;
                    getSharedPreferences("apkit_pdf", MODE_PRIVATE).edit()
                            .putString("invertMode", MODE_NAMES[which]).apply();
                    pageView.applyFilter(pageFilter());
                    d.dismiss();
                })
                .setNegativeButton(android.R.string.cancel, null)
                .create();
        shown.setOnDismissListener(d -> {
            if (dialog == d) {
                dialog = null;
            }
        });
        dialog = shown;
        shown.show();
    }

    private int dialogTheme() {
        return dark ? android.R.style.Theme_Material_Dialog_Alert
                : android.R.style.Theme_Material_Light_Dialog_Alert;
    }

    // ---------------------------------------------------------------- documento

    private void readConfig() {
        try (InputStream in = getAssets().open("pdf_config.json")) {
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            int n;
            while ((n = in.read(buffer)) > 0) {
                out.write(buffer, 0, n);
            }
            JSONObject config = new JSONObject(new String(out.toByteArray(), StandardCharsets.UTF_8));
            sections = "sections".equals(config.optString("mode"));
            rawBookmarks = config.optJSONArray("bookmarks");
        } catch (IOException | JSONException e) {
            sections = false; // configuración ausente o dañada: modo lector
        }
    }

    /** Copia atómica a caché; se repite si la app se actualizó (otro PDF, mismo paquete). */
    @SuppressWarnings("deprecation")
    private File cachedCopy() throws IOException {
        String stamp;
        try {
            PackageInfo info = getPackageManager().getPackageInfo(getPackageName(), 0);
            stamp = info.versionCode + ":" + info.lastUpdateTime;
        } catch (android.content.pm.PackageManager.NameNotFoundException e) {
            stamp = "";
        }
        File target = new File(getCacheDir(), "document.pdf");
        SharedPreferences prefs = getSharedPreferences("apkit_pdf", MODE_PRIVATE);
        String saved = prefs.getString("stamp", null);
        if (target.length() > 0 && !stamp.isEmpty() && stamp.equals(saved)) {
            return target;
        }
        File temp = new File(getCacheDir(), "document.pdf.tmp");
        try (InputStream in = getAssets().open("document.pdf");
             OutputStream out = new FileOutputStream(temp)) {
            byte[] buffer = new byte[65536];
            int n;
            while ((n = in.read(buffer)) > 0) {
                out.write(buffer, 0, n);
            }
        }
        if (!temp.renameTo(target)) {
            throw new IOException("rename");
        }
        SharedPreferences.Editor editor = prefs.edit().putString("stamp", stamp);
        if (saved != null && !saved.equals(stamp)) {
            editor.remove("page"); // documento nuevo: empezar por el principio
        }
        editor.apply();
        return target;
    }

    private void openDocument() {
        worker.execute(() -> {
            String error = null;
            int count = 0;
            boolean fresh = false;
            try {
                SharedPreferences prefs = getSharedPreferences("apkit_pdf", MODE_PRIVATE);
                boolean hadPage = prefs.contains("page");
                File pdf = cachedCopy();
                fresh = hadPage && !prefs.contains("page");
                file = ParcelFileDescriptor.open(pdf, ParcelFileDescriptor.MODE_READ_ONLY);
                renderer = new PdfRenderer(file);
                count = renderer.getPageCount();
                if (count <= 0) {
                    error = "El PDF no tiene páginas.";
                }
            } catch (SecurityException e) {
                error = "Este PDF está protegido con contraseña y no se puede abrir.";
            } catch (IOException | RuntimeException e) {
                error = "No se pudo abrir el PDF: está dañado o usa un formato no compatible.";
            } catch (OutOfMemoryError e) {
                error = "No hay memoria suficiente para abrir este PDF.";
            }
            if (error != null) { // no retener recursos hasta onDestroy
                if (renderer != null) {
                    try {
                        renderer.close();
                    } catch (RuntimeException ignored) {
                        // el documento ya es inservible
                    }
                    renderer = null;
                }
                closeFile();
            }
            final String problem = error;
            final int total = count;
            final boolean reset = fresh;
            runOnUiThread(() -> {
                if (destroyed) {
                    return;
                }
                if (problem != null) {
                    showMessage(problem);
                    return;
                }
                pageCount = total;
                if (reset) {
                    page = 0;
                }
                page = Math.max(0, Math.min(page, total - 1));
                updateButtons();
                loadBookmarks();
                indexButton.setVisibility(sections ? View.VISIBLE : View.GONE);
                renderCurrent();
            });
        });
    }

    /** Solo se llama desde worker. */
    private void closeFile() {
        if (file != null) {
            try {
                file.close();
            } catch (IOException ignored) {
                // nada que recuperar
            }
            file = null;
        }
    }

    private void loadBookmarks() {
        bookmarks.clear();
        for (int i = 0; rawBookmarks != null && i < rawBookmarks.length(); i++) {
            JSONObject item = rawBookmarks.optJSONObject(i);
            if (item == null) {
                continue;
            }
            String title = item.optString("title").trim();
            int number = item.optInt("page", 0);
            if (!title.isEmpty() && number >= 1 && number <= pageCount) {
                bookmarks.add(new Bookmark(title, number - 1));
            }
        }
    }

    /** Bitmap blanco de la página. Solo se llama desde worker; cierra la Page antes de volver. */
    private Bitmap renderPage(int index, int width, long maxPixels) {
        PdfRenderer.Page current = renderer.openPage(index);
        try {
            double ratio = current.getHeight() / (double) Math.max(1, current.getWidth());
            double w = Math.max(1, width);
            double h = w * ratio;
            double shrink = Math.min(1, Math.sqrt(maxPixels / (w * h)));
            shrink = Math.min(shrink, Math.min(MAX_SIDE / w, MAX_SIDE / h));
            Bitmap bitmap = Bitmap.createBitmap(Math.max(1, (int) (w * shrink)),
                    Math.max(1, (int) (h * shrink)), Bitmap.Config.ARGB_8888);
            bitmap.eraseColor(Color.WHITE);
            current.render(bitmap, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY);
            return bitmap;
        } finally {
            current.close();
        }
    }

    private void renderCurrent() {
        if (pageCount == 0 || destroyed) {
            return;
        }
        final int width = pageView.getWidth();
        if (width == 0) {
            return; // onSizeChanged volverá a llamar
        }
        final int index = page;
        final int target = Math.round(width * zoom);
        final int mine = ++ticket;
        indicator.setText("Página " + (index + 1) + " / " + pageCount);
        updateButtons();
        worker.execute(() -> {
            if (destroyed || mine != ticket) {
                return;
            }
            long budget = Math.min(Runtime.getRuntime().maxMemory() / 32, 12_000_000L);
            Bitmap bitmap = null;
            for (int attempt = 0; attempt < 3 && bitmap == null; attempt++) {
                try {
                    bitmap = renderPage(index, target, budget >> attempt);
                } catch (OutOfMemoryError e) {
                    thumbs.evictAll();
                } catch (RuntimeException e) {
                    break;
                }
            }
            final Bitmap result = bitmap;
            runOnUiThread(() -> {
                if (destroyed || mine != ticket) {
                    if (result != null) {
                        result.recycle();
                    }
                    return;
                }
                if (result == null) {
                    pageView.setBitmap(null, index);
                    showMessage("No se pudo dibujar la página " + (index + 1) + ".");
                } else {
                    message.setVisibility(View.GONE);
                    pageView.setBitmap(result, index);
                }
            });
        });
    }

    private void goTo(int index) {
        if (pageCount == 0) {
            return;
        }
        int next = Math.max(0, Math.min(index, pageCount - 1));
        if (next != page) {
            page = next;
            getSharedPreferences("apkit_pdf", MODE_PRIVATE).edit().putInt("page", page).apply();
            renderCurrent();
        }
    }

    private void setZoom(float value) {
        if (pageCount == 0) {
            return;
        }
        float next = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, value));
        if (next != zoom) {
            pageView.zoomTo(next, pageView.getWidth() / 2f, pageView.getHeight() / 2f);
            renderCurrent();
        }
    }

    // ---------------------------------------------------------------- vista de página

    /** Dibuja la página con desplazamiento en ambos ejes, inercia y pellizco. */
    private final class PageView extends View {
        private final Paint paint = new Paint(Paint.FILTER_BITMAP_FLAG);
        private final RectF area = new RectF();
        private final OverScroller scroller;
        private final GestureDetector gestures;
        private final ScaleGestureDetector pinch;
        private Bitmap bitmap;
        private int shownPage = -1;
        private float ratio = 1.414f;
        private float x;
        private float y;

        PageView(Context context) {
            super(context);
            scroller = new OverScroller(context);
            gestures = new GestureDetector(context, new GestureDetector.SimpleOnGestureListener() {
                @Override
                public boolean onDown(MotionEvent e) {
                    scroller.forceFinished(true);
                    return true;
                }

                @Override
                public boolean onDoubleTap(MotionEvent e) {
                    if (pageCount == 0) {
                        return false;
                    }
                    zoomTo(zoom > MIN_ZOOM + 0.01f ? MIN_ZOOM : DOUBLE_TAP_ZOOM, e.getX(), e.getY());
                    renderCurrent();
                    return true;
                }

                @Override
                public boolean onScroll(MotionEvent a, MotionEvent b, float dx, float dy) {
                    x += dx;
                    y += dy;
                    clamp();
                    invalidate();
                    return true;
                }

                @Override
                public boolean onFling(MotionEvent a, MotionEvent b, float vx, float vy) {
                    scroller.fling((int) x, (int) y, (int) -vx, (int) -vy, 0, (int) maxX(), 0, (int) maxY());
                    postInvalidateOnAnimation();
                    return true;
                }
            });
            pinch = new ScaleGestureDetector(context, new ScaleGestureDetector.SimpleOnScaleGestureListener() {
                @Override
                public boolean onScale(ScaleGestureDetector detector) {
                    if (pageCount == 0) {
                        return true;
                    }
                    zoomTo(Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, zoom * detector.getScaleFactor())),
                            detector.getFocusX(), detector.getFocusY());
                    return true;
                }

                @Override
                public void onScaleEnd(ScaleGestureDetector detector) {
                    renderCurrent(); // nitidez al nuevo tamaño
                }
            });
            // "Doble toque y arrastrar" del pellizco competiría con el doble toque.
            pinch.setQuickScaleEnabled(false);
        }

        void zoomTo(float value, float focusX, float focusY) {
            float factor = value / zoom;
            x = (x + focusX) * factor - focusX;
            y = (y + focusY) * factor - focusY;
            zoom = value;
            clamp();
            invalidate();
        }

        void setBitmap(Bitmap next, int index) {
            Bitmap old = bitmap;
            bitmap = next;
            if (next != null) {
                ratio = next.getHeight() / (float) next.getWidth();
            }
            if (index != shownPage) {
                shownPage = index;
                x = 0;
                y = 0;
                scroller.forceFinished(true);
            }
            if (old != null && old != next) {
                old.recycle();
            }
            clamp();
            invalidate();
        }

        void applyFilter(ColorMatrixColorFilter filter) {
            paint.setColorFilter(filter);
            invalidate();
        }

        private float pageWidth() {
            return getWidth() * zoom;
        }

        private float maxX() {
            return Math.max(0, pageWidth() - getWidth());
        }

        private float maxY() {
            return Math.max(0, pageWidth() * ratio - getHeight());
        }

        private void clamp() {
            x = Math.max(0, Math.min(x, maxX()));
            y = Math.max(0, Math.min(y, maxY()));
        }

        @Override
        protected void onSizeChanged(int w, int h, int oldW, int oldH) {
            clamp();
            if (w != oldW) {
                post(PdfActivity.this::renderCurrent);
            }
        }

        @Override
        public boolean onTouchEvent(MotionEvent event) {
            pinch.onTouchEvent(event);
            if (!pinch.isInProgress()) {
                gestures.onTouchEvent(event);
            }
            return true;
        }

        @Override
        public void computeScroll() {
            if (scroller.computeScrollOffset()) {
                x = scroller.getCurrX();
                y = scroller.getCurrY();
                clamp();
                postInvalidateOnAnimation();
            }
        }

        @Override
        protected void onDraw(Canvas canvas) {
            if (bitmap == null || bitmap.isRecycled()) {
                return;
            }
            float height = pageWidth() * ratio;
            float top = height < getHeight() ? (getHeight() - height) / 2 : -y;
            area.set(-x, top, pageWidth() - x, top + height);
            canvas.drawBitmap(bitmap, null, area, paint);
        }
    }

    // ---------------------------------------------------------------- interfaz

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private TextView button(String text, String description, View.OnClickListener action) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setContentDescription(description);
        view.setTextSize(14);
        view.setGravity(Gravity.CENTER);
        view.setMinHeight(dp(44));
        view.setPadding(dp(2), dp(6), dp(2), dp(6)); // poco margen lateral: cabe "Siguiente" en 320 dp
        view.setSingleLine(true);
        view.setEllipsize(TextUtils.TruncateAt.END);
        view.setFocusable(true);
        view.setOnClickListener(action);
        navButtons.add(view);
        return view;
    }

    private void addWeighted(LinearLayout bar, View view, float weight) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, weight);
        params.setMargins(dp(3), 0, dp(3), 0);
        bar.addView(view, params);
    }

    private void buildUi() {
        root = new FrameLayout(this);
        column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);

        topBar = new LinearLayout(this);
        topBar.setGravity(Gravity.CENTER_VERTICAL);
        topBar.setPadding(dp(8), dp(8), dp(8), dp(8));
        indexButton = button("Índice", "Abrir índice", v -> openDrawer());
        indexButton.setVisibility(View.GONE);
        indicator = new TextView(this);
        indicator.setGravity(Gravity.CENTER);
        indicator.setTextSize(15);
        indicator.setMinHeight(dp(44));
        indicator.setOnClickListener(v -> askPage());
        themeButton = button("", "Cambiar tema", v -> {
            dark = !dark;
            getSharedPreferences("apkit_pdf", MODE_PRIVATE).edit().putBoolean("dark", dark).apply();
            applyTheme();
        });
        addWeighted(topBar, indexButton, 1);
        invertButton = button("Color", "Color de las páginas", v -> askInvertMode());
        addWeighted(topBar, indicator, 1.8f);
        addWeighted(topBar, invertButton, 1);
        addWeighted(topBar, themeButton, 1);

        FrameLayout viewport = new FrameLayout(this);
        pageView = new PageView(this);
        message = new TextView(this);
        message.setGravity(Gravity.CENTER);
        message.setTextSize(16);
        message.setPadding(dp(24), dp(24), dp(24), dp(24));
        viewport.addView(pageView, new FrameLayout.LayoutParams(-1, -1));
        viewport.addView(message, new FrameLayout.LayoutParams(-1, -1));

        bottomBar = new LinearLayout(this);
        bottomBar.setPadding(dp(5), dp(8), dp(5), dp(8));
        addWeighted(bottomBar, button("Anterior", "Página anterior", v -> goTo(page - 1)), 1.4f);
        addWeighted(bottomBar, button("−", "Alejar", v -> setZoom(zoom / 1.25f)), 0.8f);
        addWeighted(bottomBar, button("Ir a…", "Ir a una página", v -> askPage()), 1);
        addWeighted(bottomBar, button("+", "Acercar", v -> setZoom(zoom * 1.25f)), 0.8f);
        addWeighted(bottomBar, button("Siguiente", "Página siguiente", v -> goTo(page + 1)), 1.4f);

        column.addView(topBar, new LinearLayout.LayoutParams(-1, -2));
        column.addView(viewport, new LinearLayout.LayoutParams(-1, 0, 1));
        column.addView(bottomBar, new LinearLayout.LayoutParams(-1, -2));
        root.addView(column, new FrameLayout.LayoutParams(-1, -1));
        setContentView(root);
        updateButtons(); // navegación y zoom deshabilitados mientras se abre el PDF
    }

    private void showMessage(String text) {
        message.setText(text);
        message.setVisibility(View.VISIBLE);
    }

    private void updateButtons() {
        for (TextView view : navButtons) {
            String text = view.getText().toString();
            boolean enabled = view == themeButton || view == invertButton || (pageCount > 0
                    && !(text.equals("Anterior") && page == 0)
                    && !(text.equals("Siguiente") && page >= pageCount - 1));
            view.setEnabled(enabled);
            view.setAlpha(enabled ? 1f : 0.4f);
        }
    }

    private int surface() {
        return dark ? 0xFF16162A : 0xFFFFFFFF;
    }

    private int ink() {
        return dark ? 0xFFEDEDFA : 0xFF16162A;
    }

    private void applyTheme() {
        root.setBackgroundColor(dark ? 0xFF0E0E1C : 0xFFF2F2F8);
        topBar.setBackgroundColor(surface());
        bottomBar.setBackgroundColor(surface());
        indicator.setTextColor(ink());
        message.setTextColor(ink());
        themeButton.setText(dark ? "Claro" : "Oscuro");
        for (TextView view : navButtons) {
            GradientDrawable shape = new GradientDrawable();
            shape.setColor(surface());
            shape.setCornerRadius(dp(6));
            shape.setStroke(dp(1), dark ? 0xFF7D7DFF : 0xFF4D4D8F);
            view.setBackground(new RippleDrawable(
                    ColorStateList.valueOf(dark ? 0x557D7DFF : 0x334D4D8F), shape, null));
            view.setTextColor(ink());
        }
        pageView.applyFilter(pageFilter());
    }

    private void askPage() {
        if (pageCount == 0 || isFinishing() || isDestroyed()) {
            return;
        }
        if (dialog != null) {
            dialog.dismiss();
        }
        AlertDialog.Builder builder = new AlertDialog.Builder(this, dialogTheme());
        final EditText input = new EditText(builder.getContext());
        input.setInputType(InputType.TYPE_CLASS_NUMBER);
        input.setHint("1 – " + pageCount);
        final AlertDialog shown = builder
                .setTitle("Ir a la página")
                .setView(input)
                .setNegativeButton(android.R.string.cancel, null)
                .setPositiveButton(android.R.string.ok, (d, which) -> {
                    try {
                        goTo(Integer.parseInt(input.getText().toString().trim()) - 1);
                    } catch (NumberFormatException ignored) {
                        // vacío o fuera de rango de int: no hacer nada
                    }
                })
                .create();
        shown.setOnDismissListener(d -> {
            if (dialog == d) {
                dialog = null;
            }
        });
        dialog = shown;
        shown.show();
    }

    // ---------------------------------------------------------------- panel de secciones

    private void openDrawer() {
        if (drawer != null || pageCount == 0) {
            return;
        }
        FrameLayout scrim = new FrameLayout(this);
        scrim.setBackgroundColor(0x80000000);
        scrim.setOnClickListener(v -> closeDrawer());

        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setBackgroundColor(surface());
        panel.setClickable(true);
        TextView title = new TextView(this);
        title.setText(bookmarks.isEmpty() ? "Páginas" : "Secciones");
        title.setTextSize(18);
        title.setTextColor(ink());
        title.setPadding(dp(16), dp(16), dp(16), dp(12));
        panel.addView(title);
        panel.addView(bookmarks.isEmpty() ? thumbnailGrid() : bookmarkList(),
                new LinearLayout.LayoutParams(-1, 0, 1));

        int width = Math.min(dp(320), Math.round(root.getWidth() * 0.85f));
        scrim.addView(panel, new FrameLayout.LayoutParams(width, -1, Gravity.LEFT));
        drawer = scrim;
        root.addView(scrim, new FrameLayout.LayoutParams(-1, -1));
        if (Build.VERSION.SDK_INT >= 33) {
            backCallback = Back33.register(this);
        }
    }

    private void closeDrawer() {
        if (drawer == null) {
            return;
        }
        root.removeView(drawer);
        drawer = null;
        wantedThumbs.clear();
        if (Build.VERSION.SDK_INT >= 33 && backCallback != null) {
            Back33.unregister(this, backCallback);
            backCallback = null;
        }
    }

    private View bookmarkList() {
        ListView list = new ListView(this);
        list.setAdapter(new BaseAdapter() {
            public int getCount() {
                return bookmarks.size();
            }

            public Object getItem(int position) {
                return bookmarks.get(position);
            }

            public long getItemId(int position) {
                return position;
            }

            public View getView(int position, View recycled, ViewGroup parent) {
                TextView row = recycled instanceof TextView ? (TextView) recycled : new TextView(PdfActivity.this);
                Bookmark item = bookmarks.get(position);
                row.setText(item.title + "  (pág. " + (item.page + 1) + ")");
                row.setTextSize(15);
                row.setTextColor(ink());
                row.setPadding(dp(16), dp(14), dp(16), dp(14));
                return row;
            }
        });
        list.setOnItemClickListener((parent, view, position, id) -> {
            closeDrawer();
            goTo(bookmarks.get(position).page);
        });
        return list;
    }

    private View thumbnailGrid() {
        final int thumbWidth = dp(120);
        final int thumbHeight = dp(170);
        GridView grid = new GridView(this);
        grid.setNumColumns(2);
        grid.setVerticalSpacing(dp(8));
        grid.setPadding(dp(8), 0, dp(8), dp(8));
        grid.setAdapter(new BaseAdapter() {
            public int getCount() {
                return pageCount;
            }

            public Object getItem(int position) {
                return position;
            }

            public long getItemId(int position) {
                return position;
            }

            public View getView(int position, View recycled, ViewGroup parent) {
                LinearLayout cell = (LinearLayout) recycled;
                if (cell == null) {
                    cell = new LinearLayout(PdfActivity.this);
                    cell.setOrientation(LinearLayout.VERTICAL);
                    cell.setGravity(Gravity.CENTER_HORIZONTAL);
                    cell.setLayoutParams(new AbsListView.LayoutParams(-1, -2));
                    cell.addView(new ImageView(PdfActivity.this),
                            new LinearLayout.LayoutParams(thumbWidth, thumbHeight));
                    TextView label = new TextView(PdfActivity.this);
                    label.setGravity(Gravity.CENTER);
                    cell.addView(label);
                }
                ImageView image = (ImageView) cell.getChildAt(0);
                TextView label = (TextView) cell.getChildAt(1);
                label.setText(String.valueOf(position + 1));
                label.setTextColor(ink());
                image.setColorFilter(pageFilter()); // la miniatura también es contenido del PDF
                loadThumbnail(image, position, thumbWidth);
                return cell;
            }
        });
        grid.setOnItemClickListener((parent, view, position, id) -> {
            closeDrawer();
            goTo(position);
        });
        grid.setSelection(page);
        return grid;
    }

    /** Miniatura perezosa en baja resolución; se omite si la celda ya se reutilizó. */
    private void loadThumbnail(final ImageView image, final int index, final int width) {
        image.setTag(index);
        wantedThumbs.put(image, index);
        Bitmap cached = thumbs.get(index);
        image.setImageBitmap(cached);
        if (cached != null) {
            return;
        }
        worker.execute(() -> {
            if (destroyed || drawer == null || !Integer.valueOf(index).equals(wantedThumbs.get(image))) {
                return;
            }
            try {
                final Bitmap bitmap = renderPage(index, width, 80_000);
                thumbs.put(index, bitmap);
                runOnUiThread(() -> {
                    if (!destroyed && drawer != null && Integer.valueOf(index).equals(image.getTag())) {
                        image.setImageBitmap(bitmap);
                    }
                });
            } catch (RuntimeException | OutOfMemoryError e) {
                thumbs.evictAll(); // la miniatura queda vacía; el número sigue siendo pulsable
            }
        });
    }

    // ---------------------------------------------------------------- barra de estado, Atrás y ciclo de vida

    private static double channel(int value) {
        double c = value / 255.0;
        return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    }

    /** true si el negro contrasta más que el blanco sobre ese color (WCAG). */
    private static boolean prefersDarkIcons(int color) {
        double l = 0.2126 * channel((color >> 16) & 0xFF)
                + 0.7152 * channel((color >> 8) & 0xFF) + 0.0722 * channel(color & 0xFF);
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

    @SuppressWarnings("deprecation")
    private void applyStatusBarContrast() {
        if (Build.VERSION.SDK_INT < 23) {
            Window bar = getWindow();
            bar.setStatusBarColor(darkenForLightIcons(bar.getStatusBarColor()));
            return;
        }
        Window window = getWindow();
        int color = window.getStatusBarColor();
        boolean light = prefersDarkIcons(color);
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController controller = window.getInsetsController();
            if (controller != null) {
                controller.setSystemBarsAppearance(
                        light ? WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS : 0,
                        WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS);
            }
        } else {
            View decor = window.getDecorView();
            int flags = decor.getSystemUiVisibility();
            decor.setSystemUiVisibility(light ? flags | View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
                    : flags & ~View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
        }
    }

    @TargetApi(33)
    private static final class Back33 {
        static Object register(final PdfActivity activity) {
            OnBackInvokedCallback callback = new OnBackInvokedCallback() {
                @Override
                public void onBackInvoked() {
                    activity.closeDrawer();
                }
            };
            activity.getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, callback);
            return callback;
        }

        static void unregister(PdfActivity activity, Object callback) {
            activity.getOnBackInvokedDispatcher().unregisterOnBackInvokedCallback(
                    (OnBackInvokedCallback) callback);
        }
    }

    @SuppressWarnings("deprecation")
    @Override
    public void onBackPressed() {
        if (drawer != null) {
            closeDrawer();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putInt("page", page);
        out.putFloat("zoom", zoom);
    }

    @Override
    protected void onDestroy() {
        destroyed = true;
        if (dialog != null) {
            dialog.dismiss();
            dialog = null;
        }
        closeDrawer();
        pageView.setBitmap(null, -1);
        // El cierre va al final de la cola del mismo hilo que usa PdfRenderer.
        worker.execute(() -> {
            if (renderer != null) {
                renderer.close();
                renderer = null;
            }
            closeFile();
            thumbs.evictAll();
        });
        worker.shutdown();
        super.onDestroy();
    }
}
