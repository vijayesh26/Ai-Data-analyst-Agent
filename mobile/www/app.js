(function () {
  const CLOUD_APP_URL = "https://ai-analyst-frontend.onrender.com";
  const retryBtn = document.getElementById("retryBtn");
  const errorBox = document.getElementById("errorBox");

  const params = new URLSearchParams(window.location.search);
  const errParam = params.get("error");
  if (errParam && errorBox) {
    errorBox.textContent = errParam;
  }

  function retry() {
    if (retryBtn) {
      retryBtn.disabled = true;
      retryBtn.textContent = "Connecting...";
    }
    window.location.replace(CLOUD_APP_URL);
  }

  if (retryBtn) {
    retryBtn.addEventListener("click", retry);
  }
})();
