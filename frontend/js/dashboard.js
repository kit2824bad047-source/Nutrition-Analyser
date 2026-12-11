let caloriesChart, macrosChart, weeklyTrendChart;
let activeDate = new Date().toISOString().slice(0, 10);
let categoriesMap = {};
let modalState = { mode: "add", logId: null, food: null };
let modalConfirmationId = null;
let modalSaving = false;
let selectedScanFile = null;
let selectedScanDataUrl = null;
let scanReviewItemsState = [];
let scanConfirmationId = null;
let scanInFlight = false;
let scanSaving = false;
let assistantInFlight = false;
let activeWeeklyDays = 7;

document.addEventListener("DOMContentLoaded", async () => {
    const user = await NutriAuth.requireAuth();
    if (!user) return;

    document.getElementById("userName").textContent = user.full_name || "User";
    document.getElementById("logoutBtn").addEventListener("click", () => NutriAuth.logout());

    syncDateUI();
    setupEventListeners();
    await Promise.all([loadDashboardData(), searchFoods()]);
});

function syncDateUI() {
    document.getElementById("activeDateInput").value = activeDate;
    document.getElementById("activeDateLabel").textContent = activeDate;
    document.getElementById("mealsHeadingDate").textContent = activeDate;
}

function shiftActiveDate(deltaDays) {
    const dt = new Date(`${activeDate}T00:00:00Z`);
    dt.setUTCDate(dt.getUTCDate() + deltaDays);
    activeDate = dt.toISOString().slice(0, 10);
    syncDateUI();
    loadDashboardData();
}

function setupEventListeners() {
    // Date Navigation
    document.getElementById("prevDateBtn").addEventListener("click", () => shiftActiveDate(-1));
    document.getElementById("nextDateBtn").addEventListener("click", () => shiftActiveDate(1));
    document.getElementById("todayBtn").addEventListener("click", () => {
        activeDate = new Date().toISOString().slice(0, 10);
        syncDateUI();
        loadDashboardData();
    });
    document.getElementById("activeDateInput").addEventListener("change", (e) => {
        if (e.target.value) {
            activeDate = e.target.value;
            syncDateUI();
            loadDashboardData();
        }
    });

    // Food Search
    document.getElementById("foodSearchBtn").addEventListener("click", () => searchFoods());
    document.getElementById("foodSearchInput").addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
            e.preventDefault();
            searchFoods();
        }
    });
    document.getElementById("foodCategoryFilter").addEventListener("change", () => searchFoods());

    // Custom Food Toggle & Submit
    const customPanel = document.getElementById("customFoodPanel");
    document.getElementById("toggleCustomFoodBtn").addEventListener("click", () => {
        customPanel.classList.toggle("hidden");
    });
    document.getElementById("cancelCustomFoodBtn").addEventListener("click", () => {
        customPanel.classList.add("hidden");
    });
    document.getElementById("customFoodForm").addEventListener("submit", handleCreateCustomFood);

    // Modal Events
    document.getElementById("modalCancelBtn").addEventListener("click", closeMealModal);
    document.getElementById("mealModal").addEventListener("click", (e) => {
        if (e.target.id === "mealModal") closeMealModal();
    });
    document.getElementById("modalQuantity").addEventListener("input", updateModalPreview);
    document.getElementById("modalUnit").addEventListener("change", updateModalPreview);
    ["modalManualCals", "modalManualProtein", "modalManualCarbs", "modalManualFat"].forEach((id) => {
        document.getElementById(id).addEventListener("input", updateModalPreview);
    });
    document.getElementById("mealModalForm").addEventListener("submit", handleModalSubmit);

    // Smart Meal Scanner (Upload, Camera, Drag-and-Drop, Remove, Review & Confirm)
    setupScannerListeners();

    // Stage 5: Recommendations, Weekly Insights & AI Assistant Listeners
    setupRecommendationListeners();

    // Manual Log Form
    document.getElementById("foodLogForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const alertBox = document.getElementById("dashboardAlert");
        NutriAuth.clearAlert(alertBox);

        const foodName = document.getElementById("foodName").value.trim();
        const calories = parseFloat(document.getElementById("foodCals").value);
        const protein = parseFloat(document.getElementById("foodProtein").value || 0);
        const carbs = parseFloat(document.getElementById("foodCarbs").value || 0);
        const fat = parseFloat(document.getElementById("foodFat").value || 0);
        const mealType = document.getElementById("manualMealType").value;

        if (!foodName || Number.isNaN(calories) || calories < 0 || protein < 0 || carbs < 0 || fat < 0) {
            NutriAuth.showAlert(alertBox, "Enter a valid food name and non-negative nutrition values.", "error");
            return;
        }

        const submitBtn = e.target.querySelector('button[type="submit"]');
        NutriAuth.setButtonLoading(submitBtn, true, "Processing...", "Add Record");

        try {
            await logMeal({ food_name: foodName, calories, protein, carbs, fat, meal_type: mealType, date: activeDate });
            e.target.reset();
            await loadDashboardData();
            NutriAuth.showAlert(alertBox, "Meal logged successfully.", "success");
        } catch (err) {
            NutriAuth.showAlert(alertBox, err.message || "Failed to log meal.", "error");
        } finally {
            NutriAuth.setButtonLoading(submitBtn, false, "Processing...", "Add Record");
        }
    });
}

async function searchFoods() {
    const q = document.getElementById("foodSearchInput").value.trim();
    const category = document.getElementById("foodCategoryFilter").value;
    const statusEl = document.getElementById("foodSearchStatus");
    const listEl = document.getElementById("foodSearchResults");

    statusEl.textContent = "Searching foods...";
    listEl.innerHTML = "";

    try {
        const params = new URLSearchParams({ limit: "25" });
        if (q) params.set("q", q);
        if (category) params.set("category", category);

        const data = await NutriAuth.apiFetch(`/foods/search?${params.toString()}`);
        if (data.categories && Object.keys(categoriesMap).length === 0) {
            categoriesMap = data.categories;
            populateCategoryDropdowns(data.categories);
        }

        const foods = data.foods || [];
        if (foods.length === 0) {
            statusEl.textContent = "No matching foods found. Try another search or create a custom food.";
            return;
        }

        statusEl.textContent = `Showing ${foods.length} of ${data.total} foods (nutrition per 100g)`;
        foods.forEach((food) => {
            const card = document.createElement("div");
            card.className = "food-result-card";

            const info = document.createElement("div");
            const title = document.createElement("strong");
            title.textContent = food.name;
            info.appendChild(title);

            const badge = document.createElement("span");
            badge.className = "badge-pill";
            if (food.data_quality === "user_provided") {
                badge.classList.add("badge-custom");
                badge.textContent = "Custom";
            } else if (food.data_quality === "approximate_estimate") {
                badge.classList.add("badge-estimate");
                badge.textContent = "Estimate";
            } else {
                badge.textContent = "Verified";
            }
            info.appendChild(badge);

            const meta = document.createElement("div");
            meta.className = "food-result-meta";
            const catLabel = categoriesMap[food.category] || food.category;
            meta.textContent = `${catLabel} • ${food.calories_per_100g} kcal | P ${food.protein_per_100g}g | C ${food.carbs_per_100g}g | F ${food.fat_per_100g}g (per 100g)`;
            info.appendChild(meta);

            const actions = document.createElement("div");
            actions.style.display = "flex";
            actions.style.gap = "0.4rem";

            const addBtn = document.createElement("button");
            addBtn.type = "button";
            addBtn.className = "btn btn-primary btn-sm";
            addBtn.textContent = "Add";
            addBtn.addEventListener("click", () => openAddFoodModal(food));
            actions.appendChild(addBtn);

            if (food.is_custom) {
                const delCustomBtn = document.createElement("button");
                delCustomBtn.type = "button";
                delCustomBtn.className = "btn btn-danger-outline btn-sm";
                delCustomBtn.textContent = "Delete";
                delCustomBtn.addEventListener("click", () => handleDeleteCustomFood(food));
                actions.appendChild(delCustomBtn);
            }

            card.appendChild(info);
            card.appendChild(actions);
            listEl.appendChild(card);
        });
    } catch (err) {
        statusEl.textContent = err.message || "Failed to search foods.";
    }
}

function populateCategoryDropdowns(categories) {
    const filterSel = document.getElementById("foodCategoryFilter");
    const customSel = document.getElementById("customFoodCategory");
    Object.entries(categories).forEach(([key, label]) => {
        const opt1 = document.createElement("option");
        opt1.value = key;
        opt1.textContent = label;
        filterSel.appendChild(opt1);

        const opt2 = document.createElement("option");
        opt2.value = key;
        opt2.textContent = label;
        customSel.appendChild(opt2);
    });
}

async function handleCreateCustomFood(e) {
    e.preventDefault();
    const alertEl = document.getElementById("customFoodAlert");
    const btn = document.getElementById("saveCustomFoodBtn");
    NutriAuth.clearAlert(alertEl);
    NutriAuth.setButtonLoading(btn, true, "Saving...", "Save Custom Food");

    const payload = {
        name: document.getElementById("customFoodName").value.trim(),
        category: document.getElementById("customFoodCategory").value,
        calories_per_100g: parseFloat(document.getElementById("customFoodCals").value),
        protein_per_100g: parseFloat(document.getElementById("customFoodProtein").value),
        carbs_per_100g: parseFloat(document.getElementById("customFoodCarbs").value),
        fat_per_100g: parseFloat(document.getElementById("customFoodFat").value),
        fiber_per_100g: document.getElementById("customFoodFiber").value || null,
        sugar_per_100g: document.getElementById("customFoodSugar").value || null,
    };

    try {
        const res = await NutriAuth.apiFetch("/foods/custom", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
        });
        e.target.reset();
        document.getElementById("customFoodPanel").classList.add("hidden");
        await searchFoods();
        if (res.food) openAddFoodModal(res.food);
    } catch (err) {
        NutriAuth.showAlert(alertEl, err.message, "error");
    } finally {
        NutriAuth.setButtonLoading(btn, false, "Saving...", "Save Custom Food");
    }
}

async function handleDeleteCustomFood(food) {
    if (!window.confirm(`Delete custom food "${food.name}"? Past logged meals will keep their historical nutrition values.`)) {
        return;
    }
    const alertBox = document.getElementById("dashboardAlert");
    try {
        await NutriAuth.apiFetch(`/foods/custom/${food.id}`, { method: "DELETE" });
        NutriAuth.showAlert(alertBox, `Deleted custom food "${food.name}".`, "success");
        await searchFoods();
    } catch (err) {
        NutriAuth.showAlert(alertBox, err.message, "error");
    }
}

function generateConfirmationId() {
    return (window.crypto && typeof window.crypto.randomUUID === "function")
        ? window.crypto.randomUUID()
        : `conf-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function openAddFoodModal(food, initialQuantity = 100, initialMealType = "breakfast") {
    modalState = { mode: "add", logId: null, food };
    modalConfirmationId = generateConfirmationId();
    document.getElementById("modalTitle").textContent = "Add Meal Entry";
    document.getElementById("modalFoodTitle").textContent = food.name;
    document.getElementById("modalFoodMeta").textContent = `${food.source} (${food.calories_per_100g} kcal / 100g)`;
    document.getElementById("modalFoodPortionFields").classList.remove("hidden");
    document.getElementById("modalManualFields").classList.add("hidden");

    populateModalUnits(food);
    document.getElementById("modalQuantity").value = String(initialQuantity ?? 100);
    document.getElementById("modalMealType").value = initialMealType || "breakfast";
    document.getElementById("modalDate").value = activeDate;
    NutriAuth.clearAlert(document.getElementById("modalAlert"));
    updateModalPreview();
    document.getElementById("mealModal").classList.add("open");
}

async function openEditLogModal(log) {
    NutriAuth.clearAlert(document.getElementById("modalAlert"));
    let food = null;
    if (log.food_id) {
        try {
            const resp = await NutriAuth.apiFetch(`/foods/${log.food_id}`);
            food = resp.food;
        } catch {
            food = null;
        }
    }

    modalState = { mode: "edit", logId: log.id, food };
    document.getElementById("modalTitle").textContent = "Edit Meal Entry";
    document.getElementById("modalFoodTitle").textContent = log.food_name;
    document.getElementById("modalMealType").value = log.meal_type || "snacks";
    document.getElementById("modalDate").value = log.date || activeDate;

    if (food) {
        document.getElementById("modalFoodMeta").textContent = `${food.source} (${food.calories_per_100g} kcal / 100g)`;
        document.getElementById("modalFoodPortionFields").classList.remove("hidden");
        document.getElementById("modalManualFields").classList.add("hidden");
        populateModalUnits(food);
        document.getElementById("modalQuantity").value = log.portion_grams ?? 100;
    } else {
        document.getElementById("modalFoodMeta").textContent = "Manual / Legacy entry (edit values directly)";
        document.getElementById("modalFoodPortionFields").classList.add("hidden");
        document.getElementById("modalManualFields").classList.remove("hidden");
        document.getElementById("modalManualName").value = log.food_name || "";
        document.getElementById("modalManualCals").value = log.calories ?? 0;
        document.getElementById("modalManualProtein").value = log.protein ?? 0;
        document.getElementById("modalManualCarbs").value = log.carbs ?? 0;
        document.getElementById("modalManualFat").value = log.fat ?? 0;
    }

    updateModalPreview();
    document.getElementById("mealModal").classList.add("open");
}

function populateModalUnits(food) {
    const unitSel = document.getElementById("modalUnit");
    unitSel.innerHTML = "";
    const gOpt = document.createElement("option");
    gOpt.value = "g";
    gOpt.textContent = "grams (g)";
    unitSel.appendChild(gOpt);

    const conversions = food.serving_conversions || {};
    Object.keys(conversions).forEach((label) => {
        const opt = document.createElement("option");
        opt.value = label;
        opt.textContent = label;
        unitSel.appendChild(opt);
    });
}

function updateModalPreview() {
    let cals = 0, pro = 0, carb = 0, fat = 0;
    if (modalState.food) {
        const qty = parseFloat(document.getElementById("modalQuantity").value) || 0;
        const unit = document.getElementById("modalUnit").value;
        const factor = unit === "g" ? 1 : (modalState.food.serving_conversions?.[unit] || 1);
        const grams = qty * factor;
        cals = (modalState.food.calories_per_100g * grams) / 100;
        pro = (modalState.food.protein_per_100g * grams) / 100;
        carb = (modalState.food.carbs_per_100g * grams) / 100;
        fat = (modalState.food.fat_per_100g * grams) / 100;
    } else {
        cals = parseFloat(document.getElementById("modalManualCals").value) || 0;
        pro = parseFloat(document.getElementById("modalManualProtein").value) || 0;
        carb = parseFloat(document.getElementById("modalManualCarbs").value) || 0;
        fat = parseFloat(document.getElementById("modalManualFat").value) || 0;
    }

    document.getElementById("modalPrevCals").textContent = `${Math.round(cals)}`;
    document.getElementById("modalPrevPro").textContent = `${pro.toFixed(1)}g`;
    document.getElementById("modalPrevCarb").textContent = `${carb.toFixed(1)}g`;
    document.getElementById("modalPrevFat").textContent = `${fat.toFixed(1)}g`;
}

function closeMealModal() {
    modalConfirmationId = null;
    document.getElementById("mealModal").classList.remove("open");
}

async function handleModalSubmit(e) {
    e.preventDefault();
    if (modalSaving) return;
    const modalAlert = document.getElementById("modalAlert");
    const btn = document.getElementById("modalConfirmBtn");
    const cancelBtn = document.getElementById("modalCancelBtn");
    const dashAlert = document.getElementById("dashboardAlert");
    NutriAuth.clearAlert(modalAlert);
    NutriAuth.clearAlert(dashAlert);

    const mealType = document.getElementById("modalMealType").value;
    const dateVal = document.getElementById("modalDate").value || activeDate;

    let payload;
    if (modalState.food) {
        const qty = parseFloat(document.getElementById("modalQuantity").value);
        const unit = document.getElementById("modalUnit").value;
        if (Number.isNaN(qty) || qty <= 0) {
            NutriAuth.showAlert(modalAlert, "Quantity must be greater than zero.", "error");
            return;
        }
        payload = { food_id: modalState.food.id, quantity: qty, unit, meal_type: mealType, date: dateVal };
    } else {
        const foodName = document.getElementById("modalManualName").value.trim();
        const cals = parseFloat(document.getElementById("modalManualCals").value);
        const pro = parseFloat(document.getElementById("modalManualProtein").value || 0);
        const carb = parseFloat(document.getElementById("modalManualCarbs").value || 0);
        const fat = parseFloat(document.getElementById("modalManualFat").value || 0);
        if (!foodName || Number.isNaN(cals) || cals < 0 || pro < 0 || carb < 0 || fat < 0) {
            NutriAuth.showAlert(modalAlert, "Enter valid non-negative nutrition values.", "error");
            return;
        }
        payload = { food_name: foodName, calories: cals, protein: pro, carbs: carb, fat, meal_type: mealType, date: dateVal };
    }

    if (modalState.mode === "add") {
        if (!modalConfirmationId) {
            modalConfirmationId = generateConfirmationId();
        }
        payload.confirmation_id = modalConfirmationId;
    }

    modalSaving = true;
    NutriAuth.setButtonLoading(btn, true, "Saving...", "Confirm & Save");
    if (cancelBtn) cancelBtn.disabled = true;
    try {
        if (modalState.mode === "add") {
            const res = await NutriAuth.apiFetch("/nutrition/log", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload),
            });
            const msg = res && res.duplicate
                ? "This meal entry was already saved (no duplicate created)."
                : "Meal entry added.";
            NutriAuth.showAlert(dashAlert, msg, res && res.duplicate ? "info" : "success");
        } else {
            await NutriAuth.apiFetch(`/nutrition/log/${modalState.logId}`, {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload),
            });
            NutriAuth.showAlert(dashAlert, "Meal entry updated.", "success");
        }
        closeMealModal();
        activeDate = dateVal;
        syncDateUI();
        await loadDashboardData();
    } catch (err) {
        const isUncertain = !err?.status || err.status >= 500;
        const baseMsg = err?.message || "Failed to save meal entry.";
        const hint = (isUncertain && modalState.mode === "add")
            ? " If you retry, duplicate protection will prevent saving twice."
            : "";
        NutriAuth.showAlert(modalAlert, `${baseMsg}${hint}`, "error");
    } finally {
        modalSaving = false;
        NutriAuth.setButtonLoading(btn, false, "Saving...", "Confirm & Save");
        if (cancelBtn) cancelBtn.disabled = false;
    }
}

async function deleteMealEntry(log) {
    if (!window.confirm(`Delete "${log.food_name}" (${Math.round(log.calories)} kcal)?`)) {
        return;
    }
    const dashAlert = document.getElementById("dashboardAlert");
    try {
        await NutriAuth.apiFetch(`/nutrition/log/${log.id}`, { method: "DELETE" });
        NutriAuth.showAlert(dashAlert, "Meal entry deleted.", "success");
        await loadDashboardData();
    } catch (err) {
        NutriAuth.showAlert(dashAlert, err.message || "Failed to delete entry.", "error");
    }
}

async function logMeal(data) {
    return NutriAuth.apiFetch("/nutrition/log", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
    });
}

async function loadDashboardData() {
    const alertBox = document.getElementById("dashboardAlert");
    setPhase7LoadingStates();

    const mealFilter = document.getElementById("recMealFilter")?.value || "";
    const recParams = new URLSearchParams({ date: activeDate, limit: "5" });
    if (mealFilter) recParams.set("meal_type", mealFilter);

    const [summaryRes, adviceRes, analysisRes, foodsRes, weeklyRes] = await Promise.allSettled([
        NutriAuth.apiFetch(`/nutrition/daily-summary?date=${encodeURIComponent(activeDate)}`),
        NutriAuth.apiFetch(`/recommendation/get-advice?date=${encodeURIComponent(activeDate)}`),
        NutriAuth.apiFetch(`/recommendation/analysis?date=${encodeURIComponent(activeDate)}`),
        NutriAuth.apiFetch(`/recommendation/foods?${recParams.toString()}`),
        NutriAuth.apiFetch(`/recommendation/weekly-insights?end_date=${encodeURIComponent(activeDate)}&days=${activeWeeklyDays}`),
    ]);

    if (summaryRes.status === "fulfilled") {
        const advice = adviceRes.status === "fulfilled" ? adviceRes.value : { recommendations: [] };
        updateCharts(summaryRes.value, advice);
        updateDashboardInfo(summaryRes.value, advice);
        renderMealsSections(summaryRes.value);
    } else {
        console.error("Failed to sync dashboard", summaryRes.reason);
        NutriAuth.showAlert(alertBox, summaryRes.reason?.message || "Failed to load nutrition summary.", "error");
    }

    if (analysisRes.status === "fulfilled") {
        renderDailyAnalysis(analysisRes.value);
    } else {
        renderAnalysisError(analysisRes.reason);
    }

    if (foodsRes.status === "fulfilled") {
        renderFoodRecommendations(foodsRes.value);
    } else {
        renderRecommendationsError(foodsRes.reason);
    }

    if (weeklyRes.status === "fulfilled") {
        renderWeeklyInsights(weeklyRes.value);
    } else {
        renderWeeklyInsightsError(weeklyRes.reason);
    }
}

function renderMealsSections(summary) {
    const container = document.getElementById("mealsContainer");
    container.innerHTML = "";

    const meals = summary.meals || {};
    const mealTotals = summary.meal_totals || {};
    const sections = ["breakfast", "lunch", "dinner", "snacks"];
    if (meals.uncategorized && meals.uncategorized.length > 0) {
        sections.push("uncategorized");
    }

    sections.forEach((mealKey) => {
        const entries = meals[mealKey] || [];
        const subtotal = mealTotals[mealKey] || { calories: 0, protein: 0, carbs: 0, fat: 0 };

        const card = document.createElement("div");
        card.className = "meal-section-card";

        const header = document.createElement("div");
        header.className = "meal-section-header";

        const title = document.createElement("span");
        title.className = "meal-section-title";
        title.textContent = mealKey === "uncategorized" ? "Legacy / Uncategorized" : mealKey;

        const sub = document.createElement("span");
        sub.className = "meal-subtotal";
        sub.textContent = `${Math.round(subtotal.calories)} kcal • P ${subtotal.protein}g • C ${subtotal.carbs}g • F ${subtotal.fat}g`;

        header.appendChild(title);
        header.appendChild(sub);
        card.appendChild(header);

        if (entries.length === 0) {
            const empty = document.createElement("p");
            empty.className = "text-muted";
            empty.style.fontSize = "0.85rem";
            empty.textContent = "No items logged for this meal.";
            card.appendChild(empty);
        } else {
            entries.forEach((log) => {
                const row = document.createElement("div");
                row.className = "meal-item-row";

                const details = document.createElement("div");
                const nameEl = document.createElement("strong");
                nameEl.textContent = log.food_name;
                details.appendChild(nameEl);

                const subline = document.createElement("div");
                subline.className = "food-result-meta";
                const portionTxt = log.portion_grams !== null && log.portion_grams !== undefined
                    ? `${log.portion_grams}g`
                    : "Legacy / manual entry";
                subline.textContent = `${portionTxt} • ${Math.round(log.calories)} kcal | P ${log.protein}g | C ${log.carbs}g | F ${log.fat}g`;
                details.appendChild(subline);

                const btns = document.createElement("div");
                btns.className = "meal-item-actions";

                const editBtn = document.createElement("button");
                editBtn.type = "button";
                editBtn.className = "btn btn-outline btn-sm";
                editBtn.textContent = "Edit";
                editBtn.addEventListener("click", () => openEditLogModal(log));

                const delBtn = document.createElement("button");
                delBtn.type = "button";
                delBtn.className = "btn btn-danger-outline btn-sm";
                delBtn.textContent = "Delete";
                delBtn.addEventListener("click", () => deleteMealEntry(log));

                btns.appendChild(editBtn);
                btns.appendChild(delBtn);

                row.appendChild(details);
                row.appendChild(btns);
                card.appendChild(row);
            });
        }

        container.appendChild(card);
    });
}

function updateDashboardInfo(summary, advice) {
    const consumedCals = summary.consumed?.calories ?? 0;
    const targetCals = summary.target?.calories;
    const remainingCals = summary.remaining?.calories;

    document.getElementById("consumedCals").innerText = Math.round(consumedCals);
    document.getElementById("targetCals").innerText = targetCals !== null && targetCals !== undefined ? Math.round(targetCals) : "--";
    document.getElementById("remainingCals").innerText =
        remainingCals !== null && remainingCals !== undefined ? Math.round(remainingCals) : "--";

    const pConsumed = Math.round(summary.consumed?.protein ?? 0);
    const cConsumed = Math.round(summary.consumed?.carbs ?? 0);
    const fConsumed = Math.round(summary.consumed?.fat ?? 0);
    const pTarget = summary.target?.macros?.protein;
    const cTarget = summary.target?.macros?.carbs;
    const fTarget = summary.target?.macros?.fat;

    document.getElementById("macroProteinText").textContent = `${pConsumed} / ${pTarget !== null && pTarget !== undefined ? Math.round(pTarget) : "--"} g`;
    document.getElementById("macroCarbsText").textContent = `${cConsumed} / ${cTarget !== null && cTarget !== undefined ? Math.round(cTarget) : "--"} g`;
    document.getElementById("macroFatText").textContent = `${fConsumed} / ${fTarget !== null && fTarget !== undefined ? Math.round(fTarget) : "--"} g`;

    const alertBox = document.getElementById("dashboardAlert");
    const calcStatus = summary.nutrition_profile?.calculation_status;
    if (calcStatus && calcStatus !== "ok" && !alertBox.classList.contains("alert-success")) {
        const msg = (summary.nutrition_profile?.warnings || []).join(" ") || "Update your nutrition profile to view personalized targets.";
        NutriAuth.showAlert(alertBox, msg, summary.nutrition_profile?.requires_professional_review ? "error" : "info");
    }

    const adviceList = document.getElementById("adviceList");
    adviceList.innerHTML = "";

    if (advice.recommendations && advice.recommendations.length > 0) {
        advice.recommendations.forEach((a) => {
            const card = document.createElement("div");
            card.className = "glass-card";
            card.style.padding = "10px";
            card.style.marginBottom = "8px";
            card.style.fontSize = "0.9rem";
            card.style.background = "rgba(142, 247, 215, 0.1)";
            card.style.borderColor = "rgba(142, 247, 215, 0.2)";
            card.textContent = `🔹 ${a}`;
            adviceList.appendChild(card);
        });
    } else {
        const p = document.createElement("p");
        p.className = "text-muted";
        p.textContent = "No specific advice yet. Keep logging!";
        adviceList.appendChild(p);
    }
}

function updateCharts(summary, advice) {
    if (typeof Chart === "undefined") return;
    const calCtx = document.getElementById("caloriesChart").getContext("2d");
    const macroCtx = document.getElementById("macrosChart").getContext("2d");

    const consumedCals = summary.consumed?.calories ?? 0;
    const targetCals = summary.target?.calories ?? 0;
    const remaining = targetCals > 0 ? Math.max(0, targetCals - consumedCals) : (consumedCals > 0 ? 0 : 1);

    if (caloriesChart) caloriesChart.destroy();
    caloriesChart = new Chart(calCtx, {
        type: "doughnut",
        data: {
            datasets: [
                {
                    data: [consumedCals, remaining],
                    backgroundColor: ["#8ef7d7", "rgba(255, 255, 255, 0.05)"],
                    borderWidth: 0,
                },
            ],
        },
        options: { cutout: "85%", plugins: { legend: { display: false } } },
    });

    if (macrosChart) macrosChart.destroy();
    macrosChart = new Chart(macroCtx, {
        type: "bar",
        data: {
            labels: ["PRO", "CHO", "FAT"],
            datasets: [
                {
                    label: "Consumed",
                    data: [summary.consumed?.protein ?? 0, summary.consumed?.carbs ?? 0, summary.consumed?.fat ?? 0],
                    backgroundColor: "#8ef7d7",
                    borderRadius: 6,
                },
                {
                    label: "Goal",
                    data: [
                        summary.target?.macros?.protein ?? 0,
                        summary.target?.macros?.carbs ?? 0,
                        summary.target?.macros?.fat ?? 0,
                    ],
                    backgroundColor: "rgba(255, 255, 255, 0.05)",
                    borderRadius: 6,
                },
            ],
        },
        options: {
            indexAxis: "y",
            responsive: true,
            maintainAspectRatio: false,
            scales: {
                x: { display: false },
                y: { grid: { display: false }, ticks: { color: "#94a3b8" } },
            },
            plugins: { legend: { display: false } },
        },
    });
}


function setupScannerListeners() {
    const fileInput = document.getElementById("foodImage");
    const cameraInput = document.getElementById("foodCameraInput");
    const scannerZone = document.getElementById("scannerZone");
    const clearBtn = document.getElementById("clearScanImageBtn");
    const scanBtn = document.getElementById("scanBtn");

    document.getElementById("selectPhotoBtn").addEventListener("click", () => fileInput.click());
    document.getElementById("cameraPhotoBtn").addEventListener("click", () => cameraInput.click());

    fileInput.addEventListener("change", (e) => {
        if (e.target.files[0]) handleScanFileSelection(e.target.files[0]);
    });
    cameraInput.addEventListener("change", (e) => {
        if (e.target.files[0]) handleScanFileSelection(e.target.files[0]);
    });

    scannerZone.addEventListener("dragover", (e) => {
        e.preventDefault();
        scannerZone.classList.add("drag-over");
    });
    scannerZone.addEventListener("dragleave", () => {
        scannerZone.classList.remove("drag-over");
    });
    scannerZone.addEventListener("drop", (e) => {
        e.preventDefault();
        scannerZone.classList.remove("drag-over");
        const file = e.dataTransfer?.files?.[0];
        if (file) handleScanFileSelection(file);
    });

    clearBtn.addEventListener("click", resetScannerState);
    scanBtn.addEventListener("click", analyzeSelectedMealPhoto);
    document.getElementById("addScanItemBtn").addEventListener("click", () => {
        scanReviewItemsState.push({
            food_name: "",
            portion_grams: 100,
            calories: 0,
            protein: 0,
            carbs: 0,
            fat: 0,
            data_quality: "ai_estimate",
            nutrition_source: "ai_estimate",
            source: "Manual / AI review entry",
            uncertainty_note: "",
            matched_food: null,
            catalogue_candidates: [],
            ai_snapshot: null,
        });
        renderScanReviewItems();
    });
    document.getElementById("cancelScanBtn").addEventListener("click", () => {
        closeScanReviewPanel();
        NutriAuth.showAlert(document.getElementById("scanAlert"), "Meal scan cancelled. No entries were saved.", "info");
    });
    document.getElementById("confirmScanBtn").addEventListener("click", confirmAndSaveScannedMeal);
}

function handleScanFileSelection(file) {
    const scanAlert = document.getElementById("scanAlert");
    NutriAuth.clearAlert(scanAlert);

    const allowedTypes = ["image/jpeg", "image/png", "image/webp"];
    if (file.type && !allowedTypes.includes(file.type.toLowerCase())) {
        NutriAuth.showAlert(scanAlert, "Unsupported file type. Please choose a JPG, PNG, or WEBP image.", "error");
        return;
    }
    if (file.size > 8 * 1024 * 1024) {
        NutriAuth.showAlert(scanAlert, "Image exceeds the 8 MB upload limit.", "error");
        return;
    }

    selectedScanFile = file;
    const reader = new FileReader();
    reader.onload = (event) => {
        selectedScanDataUrl = event.target.result;
        const preview = document.getElementById("scanPreview");
        preview.innerHTML = "";
        const img = document.createElement("img");
        img.src = selectedScanDataUrl;
        img.alt = "Selected meal preview";
        img.style.maxHeight = "100%";
        img.style.maxWidth = "100%";
        img.style.borderRadius = "12px";
        img.style.objectFit = "cover";
        preview.appendChild(img);
        document.getElementById("clearScanImageBtn").classList.remove("hidden");
        closeScanReviewPanel();
    };
    reader.readAsDataURL(file);
}

function resetScannerState() {
    selectedScanFile = null;
    selectedScanDataUrl = null;
    document.getElementById("foodImage").value = "";
    document.getElementById("foodCameraInput").value = "";
    const preview = document.getElementById("scanPreview");
    preview.textContent = "Drag & drop a meal photo here, or choose a file (JPG, PNG, WEBP up to 8 MB)";
    document.getElementById("clearScanImageBtn").classList.add("hidden");
    NutriAuth.clearAlert(document.getElementById("scanAlert"));
    closeScanReviewPanel();
}

function closeScanReviewPanel() {
    scanReviewItemsState = [];
    scanConfirmationId = null;
    document.getElementById("scanReviewItems").innerHTML = "";
    document.getElementById("scanReviewPanel").classList.add("hidden");
}

async function analyzeSelectedMealPhoto() {
    if (scanInFlight) return;
    const scanAlert = document.getElementById("scanAlert");
    NutriAuth.clearAlert(scanAlert);

    if (!selectedScanFile) {
        NutriAuth.showAlert(scanAlert, "Select or drop a meal image first.", "error");
        return;
    }

    const scanBtn = document.getElementById("scanBtn");
    const scannerLine = document.getElementById("scannerLine");
    scanInFlight = true;
    NutriAuth.setButtonLoading(scanBtn, true, "Analyzing meal...", "Analyze Photo");
    scannerLine.style.display = "block";

    const formData = new FormData();
    formData.append("image", selectedScanFile);

    try {
        const result = await NutriAuth.apiFetch("/food/recognize", { method: "POST", body: formData });
        openScanReviewPanel(result);
    } catch (err) {
        console.error("Food recognition failed", err);
        NutriAuth.showAlert(scanAlert, err.message || "Food recognition failed. Please try again or log manually.", "error");
    } finally {
        scanInFlight = false;
        NutriAuth.setButtonLoading(scanBtn, false, "Analyzing meal...", "Analyze Photo");
        scannerLine.style.display = "none";
    }
}

function openScanReviewPanel(result) {
    scanConfirmationId = (window.crypto && typeof window.crypto.randomUUID === "function")
        ? window.crypto.randomUUID()
        : `conf-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
    const panel = document.getElementById("scanReviewPanel");
    const thumb = document.getElementById("scanReviewThumb");
    if (selectedScanDataUrl) {
        thumb.src = selectedScanDataUrl;
        thumb.classList.remove("hidden");
    } else {
        thumb.classList.add("hidden");
    }

    const confPct = Math.round((result.overall_confidence || 0) * 100);
    const multiTxt = result.multiple_foods_detected ? "Multiple food items detected" : "Single item view";
    document.getElementById("scanConfidenceText").textContent = `${multiTxt} • Estimated confidence: ${confPct}%`;

    const uncertaintyBanner = document.getElementById("scanUncertaintyBanner");
    const notices = [];
    if (result.uncertain && result.uncertainty_reason) notices.push(result.uncertainty_reason);
    if (result.limitations && result.limitations.length > 0) notices.push(result.limitations.join(" "));
    if (notices.length > 0) {
        uncertaintyBanner.textContent = notices.join(" ");
        uncertaintyBanner.style.display = "block";
    } else {
        uncertaintyBanner.style.display = "none";
    }

    document.getElementById("scanDisclaimerText").textContent = result.disclaimer || "";
    document.getElementById("scanMealType").value = "lunch";
    document.getElementById("scanMealDate").value = activeDate;

    scanReviewItemsState = (result.items || []).map((item) => ({
        food_name: item.food_name || "",
        portion_grams: item.portion_grams ?? 100,
        calories: item.calories ?? 0,
        protein: item.protein ?? 0,
        carbs: item.carbs ?? 0,
        fat: item.fat ?? 0,
        data_quality: item.data_quality || "ai_estimate",
        nutrition_source: item.nutrition_source || "ai_estimate",
        source: item.source || "AI estimate (Gemini)",
        uncertainty_note: item.uncertainty_note || "",
        matched_food: item.matched_food || null,
        catalogue_candidates: item.catalogue_candidates || [],
        ai_snapshot: {
            food_name: item.ai_detected_name || item.food_name || "",
            portion_grams: item.portion_grams ?? 100,
            calories: item.calories ?? 0,
            protein: item.protein ?? 0,
            carbs: item.carbs ?? 0,
            fat: item.fat ?? 0,
        },
    }));

    renderScanReviewItems();
    panel.classList.remove("hidden");
}

function renderScanReviewItems() {
    const container = document.getElementById("scanReviewItems");
    container.innerHTML = "";

    if (scanReviewItemsState.length === 0) {
        const empty = document.createElement("p");
        empty.className = "text-muted";
        empty.style.marginBottom = "0.75rem";
        empty.textContent = "No recognizable items returned. You can add an item manually below or cancel.";
        container.appendChild(empty);
        updateScanTotals();
        return;
    }

    scanReviewItemsState.forEach((item, idx) => {
        const card = document.createElement("div");
        card.className = "scan-item-card";

        const top = document.createElement("div");
        top.className = "scan-item-top";

        const badgeWrap = document.createElement("div");
        const titleLabel = document.createElement("strong");
        titleLabel.textContent = `Item ${idx + 1}`;
        badgeWrap.appendChild(titleLabel);

        const badge = document.createElement("span");
        badge.className = "badge-pill";
        if (item.data_quality === "verified_sourced") {
            badge.textContent = "Verified Catalogue";
        } else if (item.data_quality === "approximate_estimate") {
            badge.classList.add("badge-estimate");
            badge.textContent = "Approx Catalogue";
        } else if (item.data_quality === "user_provided") {
            badge.classList.add("badge-custom");
            badge.textContent = "Custom Food";
        } else {
            badge.classList.add("badge-ai");
            badge.textContent = "AI Estimate (Unverified)";
        }
        badgeWrap.appendChild(badge);

        const removeBtn = document.createElement("button");
        removeBtn.type = "button";
        removeBtn.className = "btn btn-danger-outline btn-sm";
        removeBtn.textContent = "Remove";
        removeBtn.addEventListener("click", () => {
            scanReviewItemsState.splice(idx, 1);
            renderScanReviewItems();
        });

        top.appendChild(badgeWrap);
        top.appendChild(removeBtn);
        card.appendChild(top);

        if (item.uncertainty_note) {
            const noteEl = document.createElement("p");
            noteEl.className = "form-hint";
            noteEl.style.marginBottom = "0.6rem";
            noteEl.textContent = item.uncertainty_note;
            card.appendChild(noteEl);
        }

        const grid = document.createElement("div");
        grid.className = "scan-item-grid";

        const makeInputGroup = (labelTxt, type, value, attrs, onChange) => {
            const grp = document.createElement("div");
            grp.className = "form-group";
            grp.style.marginBottom = "0";
            const lbl = document.createElement("label");
            lbl.className = "form-label";
            lbl.textContent = labelTxt;
            const inp = document.createElement("input");
            inp.type = type;
            inp.className = "form-control";
            inp.value = value;
            Object.entries(attrs || {}).forEach(([k, v]) => inp.setAttribute(k, v));
            inp.addEventListener("input", (e) => onChange(e.target.value));
            grp.appendChild(lbl);
            grp.appendChild(inp);
            return grp;
        };

        // Catalogue match selector if candidates exist
        if (item.catalogue_candidates && item.catalogue_candidates.length > 0) {
            const selGrp = document.createElement("div");
            selGrp.className = "form-group";
            selGrp.style.marginBottom = "0";
            selGrp.style.gridColumn = "span 2";
            const lbl = document.createElement("label");
            lbl.className = "form-label";
            lbl.textContent = "Catalogue Match";
            const sel = document.createElement("select");
            sel.className = "form-control";

            const aiOpt = document.createElement("option");
            aiOpt.value = "";
            aiOpt.textContent = "Use AI / Manual Values (unlinked)";
            sel.appendChild(aiOpt);

            item.catalogue_candidates.forEach((cand) => {
                const opt = document.createElement("option");
                opt.value = String(cand.id);
                opt.textContent = `${cand.name} (${cand.calories_per_100g} kcal/100g)`;
                if (item.matched_food && item.matched_food.id === cand.id) opt.selected = true;
                sel.appendChild(opt);
            });

            sel.addEventListener("change", (e) => {
                const val = e.target.value;
                if (!val) {
                    item.matched_food = null;
                    item.data_quality = "ai_estimate";
                    item.nutrition_source = "ai_estimate";
                    if (item.ai_snapshot) {
                        item.food_name = item.ai_snapshot.food_name;
                    }
                } else {
                    const picked = item.catalogue_candidates.find((c) => String(c.id) === val);
                    if (picked) {
                        item.matched_food = picked;
                        item.food_name = picked.name;
                        item.data_quality = picked.data_quality;
                        item.nutrition_source = picked.is_custom ? "custom_food" : "catalogue";
                        const g = parseFloat(item.portion_grams) || 100;
                        item.calories = Math.round(((picked.calories_per_100g * g) / 100) * 100) / 100;
                        item.protein = Math.round(((picked.protein_per_100g * g) / 100) * 100) / 100;
                        item.carbs = Math.round(((picked.carbs_per_100g * g) / 100) * 100) / 100;
                        item.fat = Math.round(((picked.fat_per_100g * g) / 100) * 100) / 100;
                    }
                }
                renderScanReviewItems();
            });
            selGrp.appendChild(lbl);
            selGrp.appendChild(sel);
            grid.appendChild(selGrp);
        }

        grid.appendChild(
            makeInputGroup("Food Name", "text", item.food_name, {}, (val) => {
                item.food_name = val;
            })
        );
        grid.appendChild(
            makeInputGroup("Portion (g)", "number", item.portion_grams, { step: "any", min: "0.5", max: "5000" }, (val) => {
                const newG = parseFloat(val);
                if (!Number.isNaN(newG) && newG > 0) {
                    const prevG = parseFloat(item.portion_grams) || 100;
                    item.portion_grams = newG;
                    if (item.matched_food) {
                        item.calories = Math.round(((item.matched_food.calories_per_100g * newG) / 100) * 100) / 100;
                        item.protein = Math.round(((item.matched_food.protein_per_100g * newG) / 100) * 100) / 100;
                        item.carbs = Math.round(((item.matched_food.carbs_per_100g * newG) / 100) * 100) / 100;
                        item.fat = Math.round(((item.matched_food.fat_per_100g * newG) / 100) * 100) / 100;
                    } else if (prevG > 0) {
                        const scale = newG / prevG;
                        item.calories = Math.round(item.calories * scale * 100) / 100;
                        item.protein = Math.round(item.protein * scale * 100) / 100;
                        item.carbs = Math.round(item.carbs * scale * 100) / 100;
                        item.fat = Math.round(item.fat * scale * 100) / 100;
                    }
                    const calInp = card.querySelector("[data-field='calories']");
                    const proInp = card.querySelector("[data-field='protein']");
                    const carbInp = card.querySelector("[data-field='carbs']");
                    const fatInp = card.querySelector("[data-field='fat']");
                    if (calInp) calInp.value = item.calories;
                    if (proInp) proInp.value = item.protein;
                    if (carbInp) carbInp.value = item.carbs;
                    if (fatInp) fatInp.value = item.fat;
                    updateScanTotals();
                }
            })
        );
        grid.appendChild(
            makeInputGroup("Calories", "number", item.calories, { step: "any", min: "0", "data-field": "calories" }, (val) => {
                item.calories = parseFloat(val) || 0;
                item.matched_food = null;
                updateScanTotals();
            })
        );
        grid.appendChild(
            makeInputGroup("Protein (g)", "number", item.protein, { step: "any", min: "0", "data-field": "protein" }, (val) => {
                item.protein = parseFloat(val) || 0;
                item.matched_food = null;
                updateScanTotals();
            })
        );
        grid.appendChild(
            makeInputGroup("Carbs (g)", "number", item.carbs, { step: "any", min: "0", "data-field": "carbs" }, (val) => {
                item.carbs = parseFloat(val) || 0;
                item.matched_food = null;
                updateScanTotals();
            })
        );
        grid.appendChild(
            makeInputGroup("Fat (g)", "number", item.fat, { step: "any", min: "0", "data-field": "fat" }, (val) => {
                item.fat = parseFloat(val) || 0;
                item.matched_food = null;
                updateScanTotals();
            })
        );

        card.appendChild(grid);
        container.appendChild(card);
    });

    updateScanTotals();
}

function updateScanTotals() {
    const totals = scanReviewItemsState.reduce(
        (acc, it) => {
            acc.calories += Number(it.calories) || 0;
            acc.protein += Number(it.protein) || 0;
            acc.carbs += Number(it.carbs) || 0;
            acc.fat += Number(it.fat) || 0;
            return acc;
        },
        { calories: 0, protein: 0, carbs: 0, fat: 0 }
    );
    document.getElementById("scanTotalsText").textContent =
        `Total: ${Math.round(totals.calories)} kcal | P ${totals.protein.toFixed(1)}g | C ${totals.carbs.toFixed(1)}g | F ${totals.fat.toFixed(1)}g`;
}

async function confirmAndSaveScannedMeal() {
    if (scanSaving) return;
    const scanAlert = document.getElementById("scanAlert");
    const dashAlert = document.getElementById("dashboardAlert");
    const confirmBtn = document.getElementById("confirmScanBtn");
    const cancelBtn = document.getElementById("cancelScanBtn");
    NutriAuth.clearAlert(scanAlert);

    if (scanReviewItemsState.length === 0) {
        NutriAuth.showAlert(scanAlert, "Add at least one food item before saving, or click Cancel.", "error");
        return;
    }

    for (const item of scanReviewItemsState) {
        if (!item.food_name || !item.food_name.trim()) {
            NutriAuth.showAlert(scanAlert, "Every food item must have a name.", "error");
            return;
        }
        if (item.portion_grams < 0.5 || item.calories < 0 || item.protein < 0 || item.carbs < 0 || item.fat < 0) {
            NutriAuth.showAlert(scanAlert, "Portion and nutrition values must be valid non-negative numbers.", "error");
            return;
        }
    }

    const mealType = document.getElementById("scanMealType").value;
    const mealDate = document.getElementById("scanMealDate").value || activeDate;
    if (!scanConfirmationId) {
        scanConfirmationId = (window.crypto && typeof window.crypto.randomUUID === "function")
            ? window.crypto.randomUUID()
            : `conf-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
    }
    const itemsPayload = scanReviewItemsState.map((item) => (
        item.matched_food
            ? {
                  food_id: item.matched_food.id,
                  portion_grams: item.portion_grams,
              }
            : {
                  food_name: item.food_name.trim(),
                  calories: item.calories,
                  protein: item.protein,
                  carbs: item.carbs,
                  fat: item.fat,
                  portion_grams: item.portion_grams,
                  source_type: "gemini_scan",
              }
    ));

    scanSaving = true;
    NutriAuth.setButtonLoading(confirmBtn, true, "Saving meal...", "Confirm & Save Meal");
    if (cancelBtn) cancelBtn.disabled = true;

    try {
        const res = await NutriAuth.apiFetch("/nutrition/log-meal", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                meal_type: mealType,
                date: mealDate,
                confirmation_id: scanConfirmationId,
                items: itemsPayload,
            }),
        });

        const savedCount = (res.logs || itemsPayload).length;
        resetScannerState();
        activeDate = mealDate;
        syncDateUI();
        await loadDashboardData();
        const msg = res.duplicate
            ? "This meal confirmation was already saved (no duplicates created)."
            : `Saved ${savedCount} confirmed meal item(s) to ${mealType} (${mealDate}).`;
        NutriAuth.showAlert(dashAlert, msg, "success");
    } catch (err) {
        NutriAuth.showAlert(scanAlert, err.message || "Failed to save meal. No items were saved.", "error");
    } finally {
        scanSaving = false;
        NutriAuth.setButtonLoading(confirmBtn, false, "Saving meal...", "Confirm & Save Meal");
        if (cancelBtn) cancelBtn.disabled = false;
    }
}

// =============================================================================
// Phase 7 Stage 5: Daily Analysis, Recommendations, Weekly Insights & Assistant
// =============================================================================

function createDataQualityBadge(dataQuality) {
    const badge = document.createElement("span");
    badge.className = "badge-pill";
    if (dataQuality === "verified_sourced") {
        badge.textContent = "Verified Catalogue";
    } else if (dataQuality === "approximate_estimate") {
        badge.classList.add("badge-estimate");
        badge.textContent = "Approx Estimate";
    } else if (dataQuality === "user_provided") {
        badge.classList.add("badge-custom");
        badge.textContent = "Custom Food";
    } else {
        badge.classList.add("badge-ai");
        badge.textContent = "AI Estimate (Unverified)";
    }
    return badge;
}

function setupRecommendationListeners() {
    const mealFilter = document.getElementById("recMealFilter");
    if (mealFilter) {
        mealFilter.addEventListener("change", () => loadFoodRecommendations());
    }
    const refreshBtn = document.getElementById("recRefreshBtn");
    if (refreshBtn) {
        refreshBtn.addEventListener("click", () => loadFoodRecommendations());
    }
    const weeklySelect = document.getElementById("weeklyDaysSelect");
    if (weeklySelect) {
        weeklySelect.addEventListener("change", (e) => {
            const parsed = parseInt(e.target.value, 10);
            activeWeeklyDays = Number.isInteger(parsed) && parsed >= 1 && parsed <= 31 ? parsed : 7;
            loadWeeklyInsights();
        });
    }

    const qInput = document.getElementById("assistantQuestionInput");
    const countEl = document.getElementById("assistantCharCount");
    const syncCharCount = () => {
        if (!qInput || !countEl) return;
        const len = qInput.value.length;
        countEl.textContent = `${len} / 300`;
        countEl.style.color = len > 300 ? "#fca5a5" : "";
    };
    if (qInput) {
        qInput.addEventListener("input", syncCharCount);
    }

    document.querySelectorAll(".chip-btn[data-question]").forEach((btn) => {
        btn.addEventListener("click", () => {
            if (!qInput) return;
            qInput.value = btn.getAttribute("data-question") || "";
            syncCharCount();
            qInput.focus();
        });
    });

    const assistantForm = document.getElementById("assistantForm");
    if (assistantForm) {
        assistantForm.addEventListener("submit", handleAssistantSubmit);
    }
}

function setPhase7LoadingStates() {
    const anaAlert = document.getElementById("analysisAlert");
    const recAlert = document.getElementById("recAlert");
    const wkAlert = document.getElementById("weeklyAlert");
    NutriAuth.clearAlert(anaAlert);
    NutriAuth.clearAlert(recAlert);
    NutriAuth.clearAlert(wkAlert);

    const logBadge = document.getElementById("analysisLoggingBadge");
    if (logBadge) {
        logBadge.className = "badge-pill badge-neutral";
        logBadge.textContent = "Loading...";
    }
    const recList = document.getElementById("recList");
    if (recList) {
        recList.innerHTML = '<p class="text-muted">Loading recommendations...</p>';
    }
}

async function loadFoodRecommendations() {
    const recAlert = document.getElementById("recAlert");
    const recList = document.getElementById("recList");
    const refreshBtn = document.getElementById("recRefreshBtn");
    NutriAuth.clearAlert(recAlert);
    if (recList) recList.innerHTML = '<p class="text-muted">Loading recommendations...</p>';
    NutriAuth.setButtonLoading(refreshBtn, true, "Loading...", "Refresh");

    try {
        const mealFilter = document.getElementById("recMealFilter")?.value || "";
        const params = new URLSearchParams({ date: activeDate, limit: "5" });
        if (mealFilter) params.set("meal_type", mealFilter);
        const data = await NutriAuth.apiFetch(`/recommendation/foods?${params.toString()}`);
        renderFoodRecommendations(data);
    } catch (err) {
        renderRecommendationsError(err);
    } finally {
        NutriAuth.setButtonLoading(refreshBtn, false, "Loading...", "Refresh");
    }
}

async function loadWeeklyInsights() {
    const wkAlert = document.getElementById("weeklyAlert");
    NutriAuth.clearAlert(wkAlert);
    try {
        const data = await NutriAuth.apiFetch(
            `/recommendation/weekly-insights?end_date=${encodeURIComponent(activeDate)}&days=${activeWeeklyDays}`
        );
        renderWeeklyInsights(data);
    } catch (err) {
        renderWeeklyInsightsError(err);
    }
}

function renderDailyAnalysis(analysis) {
    const dateEl = document.getElementById("analysisDateText");
    if (dateEl) dateEl.textContent = analysis.date || activeDate;

    const logBadge = document.getElementById("analysisLoggingBadge");
    if (logBadge) {
        logBadge.className = "badge-pill";
        if (analysis.logging_status === "logged") {
            logBadge.textContent = "Logged";
        } else if (analysis.logging_status === "partially_logged") {
            logBadge.classList.add("badge-estimate");
            logBadge.textContent = "Partially Logged";
        } else {
            logBadge.classList.add("badge-neutral");
            logBadge.textContent = "Unlogged";
        }
    }

    const targetBadge = document.getElementById("analysisTargetBadge");
    if (targetBadge) {
        targetBadge.classList.remove("hidden", "badge-neutral", "badge-estimate", "badge-danger");
        if (analysis.target_status === "ok") {
            targetBadge.textContent = "Targets Active";
        } else if (analysis.target_status === "under_18_guidance_required") {
            targetBadge.classList.add("badge-danger");
            targetBadge.textContent = "Under-18 Guidance";
        } else {
            targetBadge.classList.add("badge-estimate");
            targetBadge.textContent = "Profile Needed";
        }
    }

    const alertEl = document.getElementById("analysisAlert");
    NutriAuth.clearAlert(alertEl);
    if (analysis.target_status !== "ok") {
        const msg = (analysis.warnings && analysis.warnings[0]) || "Complete your nutrition profile to enable personalized targets.";
        NutriAuth.showAlert(
            alertEl,
            msg,
            analysis.target_status === "under_18_guidance_required" ? "error" : "info"
        );
    }

    const grid = document.getElementById("analysisNutrientGrid");
    if (grid) {
        grid.innerHTML = "";
        const meta = [
            { key: "calories", label: "Calories", unit: "kcal", roundInt: true },
            { key: "protein", label: "Protein", unit: "g", roundInt: false },
            { key: "carbs", label: "Carbohydrates", unit: "g", roundInt: false },
            { key: "fat", label: "Fat", unit: "g", roundInt: false },
        ];
        meta.forEach(({ key, label, unit, roundInt }) => {
            const item = (analysis.nutrients && analysis.nutrients[key]) || {};
            const card = document.createElement("div");
            card.className = "analysis-nutrient-card";

            const top = document.createElement("div");
            top.className = "analysis-nutrient-top";
            const nameEl = document.createElement("strong");
            nameEl.textContent = label;
            const stBadge = document.createElement("span");
            stBadge.className = "badge-pill";

            const statusMap = {
                under_target: { txt: "Under", cls: "badge-warn" },
                on_track: { txt: "On Track", cls: "" },
                over_target: { txt: "Over", cls: "badge-danger" },
                empty: { txt: "Empty", cls: "badge-neutral" },
                no_target: { txt: "No Target", cls: "badge-neutral" },
            };
            const stInfo = statusMap[item.status] || { txt: item.status || "--", cls: "badge-neutral" };
            if (stInfo.cls) stBadge.classList.add(stInfo.cls);
            stBadge.textContent = item.percent !== null && item.percent !== undefined ? `${item.percent}% • ${stInfo.txt}` : stInfo.txt;
            top.appendChild(nameEl);
            top.appendChild(stBadge);

            const valEl = document.createElement("div");
            valEl.className = "analysis-values";
            const consumedFmt = roundInt ? Math.round(item.consumed ?? 0) : Number(item.consumed ?? 0).toFixed(1);
            const targetFmt = item.target !== null && item.target !== undefined
                ? (roundInt ? Math.round(item.target) : Number(item.target).toFixed(1))
                : "--";
            valEl.textContent = `${consumedFmt} / ${targetFmt} ${unit}`;

            const track = document.createElement("div");
            track.className = "progress-track";
            const fill = document.createElement("div");
            fill.className = "progress-fill";
            if (item.status === "over_target") fill.classList.add("over");
            else if (item.status === "on_track") fill.classList.add("on-track");
            const pct = item.percent !== null && item.percent !== undefined ? Math.min(100, Math.max(0, item.percent)) : 0;
            fill.style.width = `${pct}%`;
            track.appendChild(fill);

            const sub = document.createElement("div");
            sub.className = "food-result-meta";
            if (item.target === null || item.target === undefined) {
                sub.textContent = "Target unavailable";
            } else if ((item.excess || 0) > 0) {
                const excFmt = roundInt ? Math.round(item.excess) : Number(item.excess).toFixed(1);
                sub.textContent = `Exceeded by: ${excFmt} ${unit}`;
            } else {
                const remFmt = roundInt ? Math.round(item.remaining ?? 0) : Number(item.remaining ?? 0).toFixed(1);
                sub.textContent = `Remaining: ${remFmt} ${unit}`;
            }

            card.appendChild(top);
            card.appendChild(valEl);
            card.appendChild(track);
            card.appendChild(sub);
            grid.appendChild(card);
        });
    }

    const metaRow = document.getElementById("analysisMetaRow");
    if (metaRow) {
        metaRow.classList.remove("hidden");
        const gaps = (analysis.primary_gaps || []).map((g) => g.charAt(0).toUpperCase() + g.slice(1));
        const exc = (analysis.exceeded_nutrients || []).map((g) => g.charAt(0).toUpperCase() + g.slice(1));
        document.getElementById("analysisPrimaryGaps").textContent = gaps.length > 0 ? gaps.join(", ") : "None";
        document.getElementById("analysisExceeded").textContent = exc.length > 0 ? exc.join(", ") : "None";
    }

    const notesBox = document.getElementById("analysisNotesBox");
    if (notesBox) {
        const qNotes = (analysis.log_quality && analysis.log_quality.notes) || [];
        const combined = [...qNotes];
        if (analysis.disclaimer) combined.push(analysis.disclaimer);
        if (combined.length > 0) {
            notesBox.textContent = combined.join(" ");
            notesBox.classList.remove("hidden");
        } else {
            notesBox.classList.add("hidden");
        }
    }
}

function renderAnalysisError(err) {
    const alertEl = document.getElementById("analysisAlert");
    NutriAuth.showAlert(alertEl, err?.message || "Failed to load daily nutrition analysis.", "error");
    const grid = document.getElementById("analysisNutrientGrid");
    if (grid) grid.innerHTML = "";
}

function renderFoodRecommendations(recData) {
    const alertEl = document.getElementById("recAlert");
    const listEl = document.getElementById("recList");
    const discEl = document.getElementById("recDisclaimer");
    NutriAuth.clearAlert(alertEl);
    if (discEl) discEl.textContent = recData.disclaimer || "";
    if (!listEl) return;
    listEl.innerHTML = "";

    const items = recData.recommendations || [];
    if (items.length === 0) {
        const msg = recData.message || (recData.warnings && recData.warnings[0]) || "No catalogue recommendations available right now.";
        NutriAuth.showAlert(alertEl, msg, "info");
        return;
    }

    items.forEach((rec) => {
        const card = document.createElement("div");
        card.className = "rec-card";

        const header = document.createElement("div");
        header.className = "rec-card-header";

        const titleWrap = document.createElement("div");
        const title = document.createElement("strong");
        title.textContent = rec.food_name;
        titleWrap.appendChild(title);
        titleWrap.appendChild(createDataQualityBadge(rec.data_quality));

        if (rec.meal_match === false) {
            const genBadge = document.createElement("span");
            genBadge.className = "badge-pill badge-neutral";
            genBadge.textContent = "General Option";
            titleWrap.appendChild(genBadge);
        }

        const catLine = document.createElement("div");
        catLine.className = "food-result-meta";
        catLine.textContent = `${rec.category_label || rec.category} • Suggested serving: ${rec.suggested_portion_grams}g`;
        titleWrap.appendChild(catLine);

        const logBtn = document.createElement("button");
        logBtn.type = "button";
        logBtn.className = "btn btn-primary btn-sm";
        logBtn.textContent = "Log Food";
        logBtn.addEventListener("click", () => openRecommendedFoodModal(rec, recData.meal_type));

        header.appendChild(titleWrap);
        header.appendChild(logBtn);
        card.appendChild(header);

        const macrosRow = document.createElement("div");
        macrosRow.className = "rec-macros-row";
        macrosRow.textContent = `${Math.round(rec.calories)} kcal | P ${rec.protein}g | C ${rec.carbs}g | F ${rec.fat}g`;
        card.appendChild(macrosRow);

        const reasonEl = document.createElement("p");
        reasonEl.className = "text-muted";
        reasonEl.style.fontSize = "0.84rem";
        reasonEl.textContent = rec.reason;
        card.appendChild(reasonEl);

        if (rec.matched_gaps && rec.matched_gaps.length > 0) {
            const gapsWrap = document.createElement("div");
            gapsWrap.className = "rec-gap-pills";
            rec.matched_gaps.forEach((gap) => {
                const pill = document.createElement("span");
                pill.className = "gap-pill";
                pill.textContent = `Addresses ${gap}`;
                gapsWrap.appendChild(pill);
            });
            card.appendChild(gapsWrap);
        }

        listEl.appendChild(card);
    });
}

function renderRecommendationsError(err) {
    const listEl = document.getElementById("recList");
    if (listEl) listEl.innerHTML = "";
    NutriAuth.showAlert(
        document.getElementById("recAlert"),
        err?.message || "Failed to load food recommendations.",
        "error"
    );
}

async function openRecommendedFoodModal(rec, mealTypeHint = null) {
    const dashAlert = document.getElementById("dashboardAlert");
    try {
        // Fetch authoritative Food record from backend rather than trusting frontend values
        const resp = await NutriAuth.apiFetch(`/foods/${rec.food_id}`);
        if (!resp || !resp.food) {
            throw new Error("Unable to load catalogue food details.");
        }
        const preferredMeal = mealTypeHint || document.getElementById("recMealFilter")?.value || "lunch";
        openAddFoodModal(resp.food, rec.suggested_portion_grams || 100, preferredMeal);
    } catch (err) {
        NutriAuth.showAlert(dashAlert, err.message || "Could not open meal confirmation dialog.", "error");
    }
}

function renderWeeklyInsights(weekly) {
    const rangeEl = document.getElementById("weeklyDateRangeText");
    if (rangeEl) rangeEl.textContent = `${weekly.start_date} to ${weekly.end_date}`;
    NutriAuth.clearAlert(document.getElementById("weeklyAlert"));

    const statsGrid = document.getElementById("weeklyStatsGrid");
    if (statsGrid) {
        statsGrid.innerHTML = "";
        const avg = weekly.averages_over_days_with_records;
        const cards = [
            {
                label: "Days with Records",
                value: `${weekly.days_with_records_count} / ${weekly.days_requested}`,
                sub: "Recorded period days",
            },
            {
                label: "Logged Days",
                value: `${weekly.logged_days_count}`,
                sub: "Multi-meal entries recorded",
            },
            {
                label: "Partially Logged",
                value: `${weekly.partially_logged_days_count}`,
                sub: "Single meal or incomplete",
            },
            {
                label: "Unlogged Days",
                value: `${weekly.unlogged_days_count}`,
                sub: "Excluded from averages",
            },
            {
                label: "Avg Calories",
                value: avg ? `${Math.round(avg.calories)} kcal` : "--",
                sub: avg ? `Across ${weekly.days_with_records_count} recorded day(s)` : "No recorded intake",
            },
            {
                label: "Avg Protein",
                value: avg ? `${avg.protein} g` : "--",
                sub: avg ? `Target: ${weekly.daily_protein_target_g ?? "--"} g` : "No recorded intake",
            },
        ];

        cards.forEach((c) => {
            const box = document.createElement("div");
            box.className = "calc-stat";
            const lbl = document.createElement("div");
            lbl.className = "calc-label";
            lbl.textContent = c.label;
            const val = document.createElement("div");
            val.className = "calc-value";
            val.textContent = c.value;
            const sub = document.createElement("div");
            sub.className = "calc-sub";
            sub.textContent = c.sub;
            box.appendChild(lbl);
            box.appendChild(val);
            box.appendChild(sub);
            statsGrid.appendChild(box);
        });
    }

    // Weekly trend chart
    const canvas = document.getElementById("weeklyTrendChart");
    if (canvas && typeof Chart !== "undefined") {
        const series = weekly.daily_series || [];
        const labels = series.map((d) => d.date.slice(5));
        const values = series.map((d) => d.calories);
        const colors = series.map((d) => {
            if (d.logging_status === "logged") return "#8ef7d7";
            if (d.logging_status === "partially_logged") return "#fcd34d";
            return "rgba(148, 163, 184, 0.2)";
        });

        const datasets = [
            {
                label: "Calories (kcal)",
                data: values,
                backgroundColor: colors,
                borderRadius: 6,
            },
        ];
        if (weekly.daily_calorie_target) {
            datasets.push({
                label: "Daily Target",
                data: series.map(() => weekly.daily_calorie_target),
                type: "line",
                borderColor: "#f472b6",
                borderDash: [5, 5],
                borderWidth: 2,
                pointRadius: 0,
                fill: false,
            });
        }

        if (weeklyTrendChart) weeklyTrendChart.destroy();
        weeklyTrendChart = new Chart(canvas.getContext("2d"), {
            type: "bar",
            data: { labels, datasets },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                scales: {
                    x: { grid: { display: false }, ticks: { color: "#94a3b8" } },
                    y: { beginAtZero: true, grid: { color: "rgba(255,255,255,0.06)" }, ticks: { color: "#94a3b8" } },
                },
                plugins: {
                    legend: { labels: { color: "#cbd5e1" } },
                },
            },
        });
    }

    const topEl = document.getElementById("weeklyTopFoods");
    if (topEl) {
        topEl.innerHTML = "";
        const topFoods = weekly.top_logged_foods || [];
        if (topFoods.length === 0) {
            const p = document.createElement("p");
            p.className = "text-muted";
            p.style.fontSize = "0.85rem";
            p.textContent = "No logged foods recorded in this period.";
            topEl.appendChild(p);
        } else {
            topFoods.forEach((f) => {
                const row = document.createElement("div");
                row.className = "weekly-top-food-row";
                const nameSpan = document.createElement("span");
                nameSpan.textContent = f.food_name;
                const metaSpan = document.createElement("span");
                metaSpan.className = "text-muted";
                metaSpan.textContent = `${f.entry_count}× • ${Math.round(f.total_calories)} kcal`;
                row.appendChild(nameSpan);
                row.appendChild(metaSpan);
                topEl.appendChild(row);
            });
        }
    }

    const notesList = document.getElementById("weeklyNotesList");
    if (notesList) {
        notesList.innerHTML = "";
        const notes = [...(weekly.data_quality_notes || [])];
        if (weekly.disclaimer) notes.push(weekly.disclaimer);
        notes.forEach((n) => {
            const li = document.createElement("li");
            li.textContent = n;
            notesList.appendChild(li);
        });
    }
}

function renderWeeklyInsightsError(err) {
    NutriAuth.showAlert(
        document.getElementById("weeklyAlert"),
        err?.message || "Failed to load weekly nutrition insights.",
        "error"
    );
}

async function handleAssistantSubmit(e) {
    e.preventDefault();
    if (assistantInFlight) return;

    const qInput = document.getElementById("assistantQuestionInput");
    const submitBtn = document.getElementById("assistantSubmitBtn");
    const alertEl = document.getElementById("assistantAlert");
    NutriAuth.clearAlert(alertEl);

    const rawQuestion = (qInput?.value || "").trim().replace(/\s+/g, " ");
    if (!rawQuestion) {
        NutriAuth.showAlert(alertEl, "Please enter a nutrition question first.", "error");
        return;
    }
    if (rawQuestion.length > 300) {
        NutriAuth.showAlert(alertEl, "Question must not exceed 300 characters.", "error");
        return;
    }

    const mealFilter = document.getElementById("recMealFilter")?.value || "";
    const payload = { question: rawQuestion, date: activeDate };
    if (mealFilter) payload.meal_type = mealFilter;

    assistantInFlight = true;
    if (qInput) qInput.disabled = true;
    NutriAuth.setButtonLoading(submitBtn, true, "Analyzing...", "Ask Assistant");

    try {
        const res = await NutriAuth.apiFetch("/recommendation/assistant", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
        });
        renderAssistantResponse(res);
    } catch (err) {
        if (err && err.status === 429) {
            const waitSec = err.retryAfter ? ` Please wait ${err.retryAfter} second(s) before trying again.` : " Please wait shortly before trying again.";
            NutriAuth.showAlert(alertEl, `Rate limit reached for the nutrition assistant.${waitSec}`, "error");
        } else {
            NutriAuth.showAlert(alertEl, err?.message || "Unable to get a response right now. Please try again.", "error");
        }
    } finally {
        assistantInFlight = false;
        if (qInput) qInput.disabled = false;
        NutriAuth.setButtonLoading(submitBtn, false, "Analyzing...", "Ask Assistant");
    }
}

function renderAssistantResponse(res) {
    const modeBadge = document.getElementById("assistantModeBadge");
    if (modeBadge) {
        modeBadge.classList.remove("hidden", "badge-ai", "badge-estimate");
        if (res.mode === "gemini_ai") {
            modeBadge.classList.add("badge-ai");
            modeBadge.textContent = "Gemini AI";
        } else {
            modeBadge.classList.add("badge-estimate");
            modeBadge.textContent = "Calculator Fallback";
        }
    }

    const box = document.getElementById("assistantResponseBox");
    if (box) box.classList.remove("hidden");

    const answerEl = document.getElementById("assistantAnswer");
    if (answerEl) answerEl.textContent = res.answer || "";

    const kpWrap = document.getElementById("assistantKeyPointsWrap");
    const kpList = document.getElementById("assistantKeyPoints");
    if (kpWrap && kpList) {
        kpList.innerHTML = "";
        const points = res.key_points || [];
        if (points.length > 0) {
            points.forEach((pt) => {
                const li = document.createElement("li");
                li.textContent = pt;
                kpList.appendChild(li);
            });
            kpWrap.classList.remove("hidden");
        } else {
            kpWrap.classList.add("hidden");
        }
    }

    const refWrap = document.getElementById("assistantRefFoodsWrap");
    const refContainer = document.getElementById("assistantRefFoods");
    if (refWrap && refContainer) {
        refContainer.innerHTML = "";
        const refs = res.referenced_foods || [];
        if (refs.length > 0) {
            refs.forEach((rf) => {
                const chip = document.createElement("div");
                chip.className = "ref-food-chip";

                const info = document.createElement("div");
                const nameEl = document.createElement("strong");
                nameEl.textContent = rf.food_name;
                info.appendChild(nameEl);
                info.appendChild(createDataQualityBadge(rf.data_quality));
                const meta = document.createElement("div");
                meta.className = "food-result-meta";
                meta.textContent = `${rf.suggested_portion_grams}g • ${Math.round(rf.calories)} kcal | P ${rf.protein}g | C ${rf.carbs}g | F ${rf.fat}g`;
                info.appendChild(meta);

                const addBtn = document.createElement("button");
                addBtn.type = "button";
                addBtn.className = "btn btn-outline btn-sm";
                addBtn.textContent = "Log Food";
                addBtn.addEventListener("click", () => openRecommendedFoodModal(rf));

                chip.appendChild(info);
                chip.appendChild(addBtn);
                refContainer.appendChild(chip);
            });
            refWrap.classList.remove("hidden");
        } else {
            refWrap.classList.add("hidden");
        }
    }

    const limWrap = document.getElementById("assistantLimitationsWrap");
    const limList = document.getElementById("assistantLimitations");
    if (limWrap && limList) {
        limList.innerHTML = "";
        const seen = new Set();
        const combined = [...(res.limitations || []), ...(res.warnings || [])].filter((item) => {
            if (!item || seen.has(item)) return false;
            seen.add(item);
            return true;
        });
        if (combined.length > 0) {
            combined.forEach((lim) => {
                const li = document.createElement("li");
                li.textContent = lim;
                limList.appendChild(li);
            });
            limWrap.classList.remove("hidden");
        } else {
            limWrap.classList.add("hidden");
        }
    }

    const discEl = document.getElementById("assistantDisclaimer");
    if (discEl) discEl.textContent = res.disclaimer || "";
}
