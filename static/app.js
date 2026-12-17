(() => {
  "use strict";

  const menuButton = document.querySelector(".sidebar-toggle");
  const navigation = document.querySelector("#main-navigation");

  function setMenuOpen(open) {
    if (!menuButton || !navigation) return;
    navigation.classList.toggle("is-open", open);
    menuButton.setAttribute("aria-expanded", String(open));
    menuButton.innerHTML = open
      ? '<span aria-hidden="true">✕</span> Close menu'
      : '<span aria-hidden="true">☰</span> Menu';
  }

  if (menuButton && navigation) {
    menuButton.addEventListener("click", () => {
      setMenuOpen(menuButton.getAttribute("aria-expanded") !== "true");
    });

    navigation.addEventListener("click", (event) => {
      if (event.target.closest("a")) setMenuOpen(false);
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && menuButton.getAttribute("aria-expanded") === "true") {
        setMenuOpen(false);
        menuButton.focus();
      }
    });

    window.addEventListener("resize", () => {
      if (window.innerWidth > 768) setMenuOpen(false);
    });
  }

  document.querySelectorAll('input[type="password"]').forEach((input) => {
    if (input.dataset.visibilityControl === "ready") return;
    input.dataset.visibilityControl = "ready";

    const wrapper = document.createElement("span");
    wrapper.className = "password-field";
    input.parentNode.insertBefore(wrapper, input);
    wrapper.appendChild(input);

    const toggle = document.createElement("button");
    toggle.className = "password-toggle";
    toggle.type = "button";
    toggle.textContent = "Show";
    toggle.setAttribute("aria-label", "Show password");
    toggle.setAttribute("aria-pressed", "false");
    wrapper.appendChild(toggle);

    toggle.addEventListener("click", () => {
      const revealing = input.type === "password";
      input.type = revealing ? "text" : "password";
      toggle.textContent = revealing ? "Hide" : "Show";
      toggle.setAttribute("aria-label", `${revealing ? "Hide" : "Show"} password`);
      toggle.setAttribute("aria-pressed", String(revealing));
      input.focus();
    });
  });

  document.querySelectorAll('form[method="post"], form[method="POST"]').forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!form.checkValidity()) return;
      if (form.dataset.submitting === "true") {
        event.preventDefault();
        return;
      }

      form.dataset.submitting = "true";
      form.setAttribute("aria-busy", "true");
      const submitter = event.submitter;
      if (submitter && submitter.tagName === "BUTTON" && !submitter.disabled) {
        submitter.dataset.originalLabel = submitter.innerHTML;
        submitter.innerHTML = '<span class="submit-spinner" aria-hidden="true"></span> Saving…';
      }
    });
  });
})();
