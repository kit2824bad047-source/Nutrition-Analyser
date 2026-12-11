(() => {
    const API_BASE = window.location.protocol.startsWith("http")
        ? "/api"
        : "http://127.0.0.1:5000/api";

    // Stored strictly in JS memory, never localStorage/sessionStorage
    let csrfToken = null;

    async function ensureCsrfToken() {
        if (csrfToken) return csrfToken;
        const res = await fetch(`${API_BASE}/auth/csrf-token`, {
            method: "GET",
            credentials: "same-origin",
        });
        if (!res.ok) {
            throw new Error("Failed to initialize security token.");
        }
        const data = await res.json();
        csrfToken = data.csrf_token;
        return csrfToken;
    }

    async function apiFetch(path, options = {}) {
        const { redirectOn401 = true, headers = {}, ...rest } = options;
        const method = (rest.method || "GET").toUpperCase();
        const finalHeaders = { ...headers };

        if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
            const token = await ensureCsrfToken();
            finalHeaders["X-CSRF-Token"] = token;
        }

        const res = await fetch(`${API_BASE}${path}`, {
            ...rest,
            method,
            headers: finalHeaders,
            credentials: "same-origin",
        });

        let payload = {};
        const contentType = res.headers.get("content-type") || "";
        if (contentType.includes("application/json")) {
            payload = await res.json().catch(() => ({}));
        }

        if (payload && payload.csrf_token) {
            csrfToken = payload.csrf_token;
        }

        if (res.status === 401 && redirectOn401) {
            window.location.href = "/login?expired=1";
            throw new Error(payload.error || "Session expired. Please log in again.");
        }

        if (!res.ok) {
            const err = new Error(payload.error || `Request failed (${res.status}).`);
            err.status = res.status;
            err.payload = payload;
            const retryHeader = res.headers && typeof res.headers.get === "function"
                ? res.headers.get("Retry-After")
                : null;
            err.retryAfter = retryHeader || payload.retry_after_seconds || null;
            throw err;
        }

        return payload;
    }

    async function getCurrentUser() {
        try {
            const data = await apiFetch("/auth/profile", { redirectOn401: false });
            return data.user || null;
        } catch {
            return null;
        }
    }

    async function requireAuth() {
        await ensureCsrfToken();
        try {
            const data = await apiFetch("/auth/profile", { redirectOn401: false });
            if (!data.user) {
                window.location.href = "/login";
                return null;
            }
            return data.user;
        } catch {
            window.location.href = "/login";
            return null;
        }
    }

    async function logout() {
        try {
            await apiFetch("/auth/logout", { method: "POST", redirectOn401: false });
        } finally {
            csrfToken = null;
            window.location.href = "/login";
        }
    }

    function showAlert(el, message, type = "error") {
        if (!el) return;
        el.textContent = message;
        el.className = `alert visible alert-${type}`;
    }

    function clearAlert(el) {
        if (!el) return;
        el.textContent = "";
        el.className = "alert";
    }

    function setButtonLoading(btn, isLoading, loadingText, defaultText) {
        if (!btn) return;
        btn.disabled = isLoading;
        btn.textContent = isLoading ? loadingText : defaultText;
    }

    window.NutriAuth = {
        API_BASE,
        ensureCsrfToken,
        apiFetch,
        getCurrentUser,
        requireAuth,
        logout,
        showAlert,
        clearAlert,
        setButtonLoading,
    };
})();
