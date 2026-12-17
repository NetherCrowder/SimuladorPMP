
// Obtiene el diálogo de carga masiva.
const importDialog = document.querySelector("[data-import-dialog]");

// Obtiene el botón que abre el diálogo de carga.
const openImportDialog = document.querySelector("[data-open-import-dialog]");

// Obtiene el botón que cierra el diálogo de carga.
const closeImportDialog = document.querySelector("[data-close-import-dialog]");

// Abre el diálogo de carga masiva.
openImportDialog?.addEventListener("click", () => {
  importDialog?.showModal();
});

// Cierra el diálogo de carga masiva.
closeImportDialog?.addEventListener("click", () => {
  importDialog?.close();
});

// Cierra el diálogo al hacer clic fuera del contenido.
importDialog?.addEventListener("click", (event) => {
  if (event.target === importDialog) {
    importDialog.close();
  }
});

// Actualiza los temas disponibles al cambiar la ruta seleccionada.
const bankRouteFilter = document.querySelector("#bank-route-filter");
const bankCategoryFilter = document.querySelector("#bank-category-filter");
const practiceRoutesData = document.querySelector("[data-practice-routes]");

if (bankRouteFilter && bankCategoryFilter && practiceRoutesData) {
  bankRouteFilter.addEventListener("change", () => {
    const routes = JSON.parse(practiceRoutesData.textContent);
    const route = routes[bankRouteFilter.value];
    bankCategoryFilter.replaceChildren();

    const allCategories = document.createElement("option");
    allCategories.value = "";
    allCategories.textContent = "Todos los temas";
    bankCategoryFilter.append(allCategories);

    if (route) {
      Object.entries(route.categories).forEach(([categoryId, label]) => {
        const option = document.createElement("option");
        option.value = categoryId;
        option.textContent = label;
        bankCategoryFilter.append(option);
      });
    }
  });
}

// Convierte las acciones de aprobación y rechazo en solicitudes sin recarga.
const validationLabels = {
  pending: "Pendiente",
  approved: "Aprobada",
  rejected: "Rechazada",
};

const bindValidationForm = (form) => {
  form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const submitButton = form.querySelector("button");
      submitButton.disabled = true;
      try {
        const response = await fetch(form.action, {
          method: "POST",
          headers: {
            "Accept": "application/json",
            "X-Requested-With": "XMLHttpRequest",
          },
          body: new URLSearchParams(new FormData(form)),
        });
        const payload = await response.json();
        if (!response.ok || !payload.success) {
          throw new Error(payload.message || "No se pudo actualizar la pregunta.");
        }

        const row = form.closest("[data-bank-row]");
        const csrfToken = form.querySelector('[name="csrf_token"]')?.value || "";
        const editLink = row.querySelector('[data-validation-actions] > a');
        const validationLabel = row.querySelector("[data-validation-label]");
        const availabilityLabel = row.querySelector("[data-availability-label]");
        const actions = row.querySelector("[data-validation-actions]");

        row.dataset.validation = payload.validation;
        row.dataset.status = payload.available ? "active" : "inactive";
        validationLabel.textContent = validationLabels[payload.validation] || payload.validation;
        availabilityLabel.textContent = payload.available ? "Sí" : "No";

        actions.replaceChildren(editLink.cloneNode(true));
        if (payload.validation !== "approved") {
          actions.append(createValidationForm(form.action, csrfToken, "approved", "Aprobar"));
        }
        if (payload.validation !== "rejected") {
          actions.append(createValidationForm(form.action, csrfToken, "rejected", "Rechazar"));
        }

        const statusFilter = document.querySelector("[data-bank-status]");
        statusFilter?.dispatchEvent(new Event("change"));
        const results = document.querySelector("[data-bank-results]");
        if (results) results.textContent = payload.message;
      } catch (error) {
        submitButton.disabled = false;
        const results = document.querySelector("[data-bank-results]");
        if (results) results.textContent = error.message;
      }
  });
};

const bindValidationForms = (container = document) => {
  container.querySelectorAll(".validation-action-form").forEach(bindValidationForm);
};

const createValidationForm = (action, csrfToken, validation, label) => {
  const validationForm = document.createElement("form");
  validationForm.className = "validation-action-form";
  validationForm.method = "post";
  validationForm.action = action;

  const csrfInput = document.createElement("input");
  csrfInput.type = "hidden";
  csrfInput.name = "csrf_token";
  csrfInput.value = csrfToken;

  const validationInput = document.createElement("input");
  validationInput.type = "hidden";
  validationInput.name = "validation_status";
  validationInput.value = validation;

  const button = document.createElement("button");
  button.className = "link-button";
  button.type = "submit";
  button.textContent = label;

  validationForm.append(csrfInput, validationInput, button);
  bindValidationForm(validationForm);
  return validationForm;
};

bindValidationForms();
