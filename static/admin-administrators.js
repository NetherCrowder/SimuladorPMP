// Obtiene el diálogo de creación de administradores.
const administratorDialog = document.querySelector("[data-administrator-dialog]");

// Obtiene el botón que abre el diálogo.
const openAdministratorDialog = document.querySelector("[data-open-administrator-dialog]");

// Obtiene el botón que cierra el diálogo.
const closeAdministratorDialog = document.querySelector("[data-close-administrator-dialog]");

// Abre el formulario de creación sin ocultar el listado.
openAdministratorDialog?.addEventListener("click", () => {
  administratorDialog?.showModal();
});

// Cierra el formulario cuando el Owner cancela.
closeAdministratorDialog?.addEventListener("click", () => {
  administratorDialog?.close();
});

// Cierra el diálogo al hacer clic fuera del formulario.
administratorDialog?.addEventListener("click", (event) => {
  if (event.target === administratorDialog) {
    administratorDialog.close();
  }
});
