# AI Data Analyst Agent — Android App (Capacitor, Cloud HTTPS Mode)

Wraps the cloud-hosted Next.js frontend over **HTTPS only** (`com.aianalyst.agent`).

- **Default launch URL**: `https://ai-analyst-frontend.onrender.com` (set in `capacitor.config.json`).
- **No "Server address" screen** and **no port 8000 health check**: opens the cloud HTTPS app directly.
- **Offline/unreachable screen**: `www/index.html` is shown only if the cloud URL fails to load, with a **Retry** button.
- **HTTPS only**: `cleartext: false` in `capacitor.config.json` and `cleartextTrafficPermitted="false"` in `android/app/src/main/res/xml/network_security_config.xml` (no debug HTTP override).
- **Downloads (PDF / Excel)**: Saved directly to Android `Downloads/` via `MediaStore.Downloads` (`AndroidBridge.saveBase64File`).
- **Local web dev unchanged**: Running `frontend/` locally without `NEXT_PUBLIC_API_URL` still resolves API calls to `http://<same-host>:8000/api/v1`.

## Build Debug APK (after live cloud URL is verified & JDK 17 + Android SDK installed)

```powershell
cd "e:\projects\Ai Data analyst Agent\mobile"
npx.cmd cap sync android
cd android
.\gradlew.bat assembleDebug
```

Expected APK output:
`e:\projects\Ai Data analyst Agent\mobile\android\app\build\outputs\apk\debug\app-debug.apk`
