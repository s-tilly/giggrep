"use strict";

document.addEventListener("DOMContentLoaded", () => {
  const dateFrom = document.getElementById("date-from-input");
  const dateTo = document.getElementById("date-to-input");
  if (!dateFrom || !dateTo) {
    return;
  }

  const syncMinDate = () => {
    if (dateFrom.value) {
      dateTo.min = dateFrom.value;
      if (dateTo.value && dateTo.value < dateFrom.value) {
        dateTo.value = dateFrom.value;
      }
    } else {
      dateTo.removeAttribute("min");
    }
  };

  const defaultToFromDate = () => {
    if (dateFrom.value && !dateTo.value) {
      dateTo.value = dateFrom.value;
    }
  };

  dateFrom.addEventListener("change", syncMinDate);
  dateTo.addEventListener("focus", defaultToFromDate);
  dateTo.addEventListener("pointerdown", defaultToFromDate);
  syncMinDate();
});
