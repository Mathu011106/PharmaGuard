/* PharmaGuard Client-Side Interactions (Vanilla JS, zero external deps) */

(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    // 1. Sidebar toggle (desktop collapse + mobile drawer)
    const toggleBtn = document.getElementById("sidebarToggle");
    const backdrop = document.getElementById("sidebarBackdrop");
    const storageKey = "pg_sidebar_collapsed";

    if (window.innerWidth >= 992 && localStorage.getItem(storageKey) === "1") {
      document.body.classList.add("sidebar-collapsed");
    }

    if (toggleBtn) {
      toggleBtn.addEventListener("click", function () {
        if (window.innerWidth < 992) {
          document.body.classList.toggle("mobile-sidebar-open");
        } else {
          document.body.classList.toggle("sidebar-collapsed");
          const isCollapsed = document.body.classList.contains("sidebar-collapsed");
          localStorage.setItem(storageKey, isCollapsed ? "1" : "0");
        }
      });
    }

    if (backdrop) {
      backdrop.addEventListener("click", function () {
        document.body.classList.remove("mobile-sidebar-open");
      });
    }

    // 2. Auto-dismiss flash toasts cleanly
    document.querySelectorAll(".pg-toast[data-auto-dismiss]").forEach(function (toastEl) {
      setTimeout(function () {
        toastEl.style.opacity = "0";
        toastEl.style.transition = "opacity 0.25s ease";
        setTimeout(function () {
          toastEl.remove();
        }, 260);
      }, 5500);
    });

    // 3. Password show/hide toggle
    document.querySelectorAll("[data-toggle-password]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const targetId = btn.getAttribute("data-toggle-password");
        const input = document.getElementById(targetId);
        if (!input) return;
        const showing = input.type === "text";
        input.type = showing ? "password" : "text";
        btn.setAttribute("aria-label", showing ? "Show password" : "Hide password");
        const icon = btn.querySelector("i");
        if (icon) {
          icon.className = showing ? "bi bi-eye" : "bi bi-eye-slash";
        }
      });
    });

    // 4. Reusable confirmation dialog for forms with data-confirm
    const confirmModalEl = document.getElementById("pgConfirmModal");
    let pendingForm = null;
    if (confirmModalEl && typeof bootstrap !== "undefined") {
      const confirmModal = new bootstrap.Modal(confirmModalEl);
      const confirmMsg = document.getElementById("pgConfirmMessage");
      const confirmOk = document.getElementById("pgConfirmOkBtn");

      document.querySelectorAll("form[data-confirm]").forEach(function (form) {
        form.addEventListener("submit", function (e) {
          if (form.dataset.confirmed === "true") return;
          e.preventDefault();
          pendingForm = form;
          if (confirmMsg) {
            confirmMsg.textContent = form.getAttribute("data-confirm");
          }
          confirmModal.show();
        });
      });

      if (confirmOk) {
        confirmOk.addEventListener("click", function () {
          if (pendingForm) {
            pendingForm.dataset.confirmed = "true";
            confirmModal.hide();
            pendingForm.submit();
          }
        });
      }
    }

    // 5. Prevent accidental double submits on regular forms marked data-single-submit
    document.querySelectorAll("form[data-single-submit]").forEach(function (form) {
      form.addEventListener("submit", function () {
        const submitBtns = form.querySelectorAll('button[type="submit"]');
        submitBtns.forEach(function (btn) {
          btn.disabled = true;
          btn.dataset.originalText = btn.innerHTML;
          btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status"></span>Processing...';
        });
      });
    });
  });

  // Expose helper for Indian Rupee formatting inside POS JS
  window.formatINR = function (paise) {
    const num = Math.abs(Math.round(Number(paise) || 0));
    const rupees = Math.floor(num / 100);
    const rem = num % 100;
    let rStr = String(rupees);
    if (rStr.length > 3) {
      const lastThree = rStr.slice(-3);
      let rest = rStr.slice(0, -3);
      const groups = [];
      while (rest.length > 2) {
        groups.unshift(rest.slice(-2));
        rest = rest.slice(0, -2);
      }
      if (rest) groups.unshift(rest);
      rStr = groups.join(",") + "," + lastThree;
    }
    const sign = paise < 0 ? "-" : "";
    return sign + "₹" + rStr + "." + String(rem).padStart(2, "0");
  };
})();
