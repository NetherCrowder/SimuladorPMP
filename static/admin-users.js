// Obtiene el diálogo que contiene el formulario de creación.
const studentDialog = document.querySelector("[data-student-dialog]");

// Obtiene el botón que abre el diálogo.
const openStudentDialog = document.querySelector("[data-open-student-dialog]");

// Obtiene el botón que cierra el diálogo sin guardar.
const closeStudentDialog = document.querySelector("[data-close-student-dialog]");

// Abre el diálogo cuando el administrador solicita crear un estudiante.
openStudentDialog?.addEventListener("click", () => {
  studentDialog?.showModal();
});

// Cierra el diálogo mediante el botón visible.
closeStudentDialog?.addEventListener("click", () => {
  studentDialog?.close();
});

// Cierra el diálogo si el usuario hace clic fuera de su contenido.
studentDialog?.addEventListener("click", (event) => {
  if (event.target === studentDialog) {
    studentDialog.close();
  }
});
