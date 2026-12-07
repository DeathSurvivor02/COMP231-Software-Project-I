
// ==========================================
// SCRIBEFLOW PATIENT DASHBOARD
// ==========================================

document.addEventListener("DOMContentLoaded", function () {

    // ======================================
    // PATIENT SEARCH
    // ======================================

    const searchForm = document.getElementById(
        "patientSearchForm"
    );

    const searchInput = document.getElementById(
        "patientSearch"
    );

    if (searchForm && searchInput) {

        searchForm.addEventListener("submit", function () {

            searchInput.value = searchInput.value.trim();

        });

    }


    // ======================================
    // INTAKE STATUS UPDATE
    // ======================================

    const statusForms = document.querySelectorAll(
        ".status-form"
    );

    statusForms.forEach(function (form) {

        form.addEventListener("submit", function () {

            const button = form.querySelector(
                'button[type="submit"]'
            );

            if (button) {

                button.disabled = true;

                button.textContent = "Saving...";

            }

        });

    });


    // ======================================
    // RESET BUTTONS WHEN RETURNING
    // ======================================

    window.addEventListener("pageshow", function () {

        statusForms.forEach(function (form) {

            const button = form.querySelector(
                'button[type="submit"]'
            );

            if (button) {

                button.disabled = false;

                button.textContent = "Save";

            }

        });

    });

});
