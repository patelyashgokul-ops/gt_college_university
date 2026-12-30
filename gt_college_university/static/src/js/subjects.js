document.addEventListener("change", (event) => {
    if (!event.target.matches(".o_cu_subjects input[name=subject]")) {
        return;
    }
    const form = event.target.form;
    const chosen = form.querySelectorAll("input[name=subject]:checked");
    const total = Array.from(chosen).reduce((sum, box) => sum + Math.round(Number(box.dataset.credits) * 100), 0);
    form.querySelector(".o_selected_total").textContent = String(total / 100);
});
