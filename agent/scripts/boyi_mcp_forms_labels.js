  // Only a visible, uniquely associated label may identify a value. Do not
  // scrape nearby free text, placeholders, hidden fields or unrelated forms.
  function labelledValue(root, names, {readOnly = false, exclude = null} = {}) {
    const labels = [...root.querySelectorAll("label")].filter(label =>
      label.offsetWidth && names.includes(label.textContent.trim().replace(/^[*＊]\s*|[：:]\s*$/g, "")));
    if (labels.length !== 1) return null;
    const label = labels[0];
    let control = label.control;
    if (!control && platform === "best") {
      const item = label.closest(".ant-form-item");
      const candidates = [...(item?.querySelectorAll("input,select,output") || [])].filter(e => e.offsetWidth);
      if (candidates.length === 1) control = candidates[0];
    }
    if (!control || control === exclude || !root.contains(control) || !control.offsetWidth ||
        !["INPUT", "OUTPUT", "SELECT"].includes(control.tagName)) return null;
    if (control.tagName === "INPUT" && !["number", "text", "tel"].includes(control.type)) return null;
    if (readOnly && control.tagName !== "OUTPUT" && !control.readOnly && !control.disabled) return null;
    if (control.tagName === "SELECT") {
      if (control.selectedOptions.length !== 1 || !control.value) return null;
      return control.selectedOptions[0].textContent.trim() || null;
    }
    return typeof control.value === "string" ? control.value.trim() || null : null;
  }
