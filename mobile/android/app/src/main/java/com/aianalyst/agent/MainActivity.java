package com.aianalyst.agent;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.MediaStore;
import android.util.Base64;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.widget.Toast;

import androidx.activity.OnBackPressedCallback;

import com.getcapacitor.BridgeActivity;
import com.getcapacitor.BridgeWebViewClient;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;

public class MainActivity extends BridgeActivity {
    private static final String ERROR_PAGE_URL = "file:///android_asset/public/index.html";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        WebView webView = getBridge().getWebView();
        webView.addJavascriptInterface(new AndroidBridge(this, webView), "AndroidBridge");
        webView.getSettings().setDomStorageEnabled(true);

        // HTTPS-only cloud app: show clean offline/retry screen if cloud URL cannot be reached
        webView.setWebViewClient(new BridgeWebViewClient(getBridge()) {
            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                super.onReceivedError(view, request, error);
                if (request != null && request.isForMainFrame()) {
                    Uri failing = request.getUrl();
                    if (failing != null && "https".equals(failing.getScheme())) {
                        String msg = Uri.encode(
                            "Unable to reach the cloud server (" + failing.getHost() + "). " +
                            "Check your internet connection and tap Retry."
                        );
                        view.post(() -> view.loadUrl(ERROR_PAGE_URL + "?error=" + msg));
                    }
                }
            }
        });

        // Native Android back button handling: navigate history back, else exit cleanly
        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                WebView wv = getBridge().getWebView();
                String currentUrl = wv.getUrl() != null ? wv.getUrl() : "";
                if (wv.canGoBack() && !currentUrl.startsWith(ERROR_PAGE_URL)) {
                    wv.goBack();
                    return;
                }
                finish();
            }
        });
    }

    public static class AndroidBridge {
        private final Context context;
        private final WebView webView;

        AndroidBridge(Context context, WebView webView) {
            this.context = context;
            this.webView = webView;
        }

        @JavascriptInterface
        public boolean saveBase64File(String base64Data, String filename, String mimeType) {
            try {
                byte[] bytes = Base64.decode(base64Data, Base64.DEFAULT);
                String safeName = (filename == null || filename.isBlank()) ? "report" : filename.replaceAll("[^a-zA-Z0-9._-]", "_");
                String safeMime = (mimeType == null || mimeType.isBlank()) ? "application/octet-stream" : mimeType;

                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    ContentResolver resolver = context.getContentResolver();
                    ContentValues values = new ContentValues();
                    values.put(MediaStore.Downloads.DISPLAY_NAME, safeName);
                    values.put(MediaStore.Downloads.MIME_TYPE, safeMime);
                    values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS);
                    Uri uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                    if (uri == null) return false;
                    try (OutputStream out = resolver.openOutputStream(uri)) {
                        if (out == null) return false;
                        out.write(bytes);
                    }
                } else {
                    File dir = context.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
                    if (dir == null) return false;
                    File outFile = new File(dir, safeName);
                    try (FileOutputStream fos = new FileOutputStream(outFile)) {
                        fos.write(bytes);
                    }
                }

                webView.post(() -> Toast.makeText(context, "Saved to Downloads: " + safeName, Toast.LENGTH_LONG).show());
                return true;
            } catch (Exception exc) {
                webView.post(() -> Toast.makeText(context, "Download failed: " + exc.getMessage(), Toast.LENGTH_LONG).show());
                return false;
            }
        }
    }
}
