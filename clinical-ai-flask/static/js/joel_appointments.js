
/*
 * COMP231 - Clinical AI Suite
 * Joel: Patient Appointment Interface
 * Tanzeef: Existing Booking API Integration
 * Sienna: Authentication and RBAC
 * Haris: Integration
 */

document.addEventListener("DOMContentLoaded", () => {
    const form = document.getElementById("joel-appointment-form");

    if (!form) return;

    form.addEventListener("submit", async (event) => {
        event.preventDefault();

        const clinician = document.getElementById("appointment_clinician").value;
        const date = document.getElementById("appointment_date").value;
        const time = document.getElementById("appointment_time").value;
        const reason = document.getElementById("reason_for_visit").value.trim();

        const button = form.querySelector('button[type="submit"]');
        button.disabled = true;
        button.textContent = "Booking...";

        try {
            const response = await fetch("/api/bot/book", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                credentials: "same-origin",
                body: JSON.stringify({
                    clinician: clinician,
                    datetime: `${date}T${time}`,
                    reason: reason
                })
            });

            const result = await response.json();

            if (!response.ok) {
                throw new Error(result.error || "Booking failed.");
            }

            alert("Appointment booked successfully!");
            window.location.reload();

        } catch (error) {
            alert(error.message);
        } finally {
            button.disabled = false;
            button.textContent = "Book Appointment";
        }
    });
});

// JOEL - Patient appointment cancellation
// TANZEEF - Receptionist chatbot integration
// SIENNA - Existing patient authorization

document.addEventListener("DOMContentLoaded", () => {
    const sessionId = "joel-appointments-page";

    document.querySelectorAll(".joel-cancel-btn").forEach(button => {
        button.addEventListener("click", async () => {
            const appointmentId = button.dataset.appointmentId;

            if (!confirm(`Cancel appointment #${appointmentId}?`)) {
                return;
            }

            button.disabled = true;

            try {
                const modeResponse = await fetch("/api/bot/mode", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    credentials: "same-origin",
                    body: JSON.stringify({
                        session_id: sessionId,
                        mode: "receptionist"
                    })
                });

                if (!modeResponse.ok) {
                    throw new Error("Unable to access receptionist.");
                }

                const response = await fetch("/api/bot/message", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    credentials: "same-origin",
                    body: JSON.stringify({
                        session_id: sessionId,
                        message: `Cancel #${appointmentId}`
                    })
                });

                const result = await response.json();

                if (!response.ok || result.access_denied || !result.valid) {
                    throw new Error(result.reply || result.error || "Cancellation failed.");
                }

                alert(result.reply || "Appointment cancelled.");
                window.location.reload();

            } catch (error) {
                alert(error.message);
            } finally {
                button.disabled = false;
            }
        });
    });
});

// JOEL - Patient appointment rescheduling
// TANZEEF - Existing receptionist workflow
// SIENNA - Patient ownership authorization

document.addEventListener("DOMContentLoaded", () => {
    const sessionId = "joel-appointments-page";

    document.querySelectorAll(".joel-reschedule-btn").forEach(button => {
        button.addEventListener("click", async () => {
            const appointmentId = button.dataset.appointmentId;

            const newDateTime = prompt(
                `Enter the new date and time for appointment #${appointmentId}\n` +
                "Format: YYYY-MM-DDTHH:MM"
            );

            if (newDateTime === null) return;

            const value = newDateTime.trim();

            if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) {
                alert("Invalid format. Example: 2026-12-14T10:00");
                return;
            }

            button.disabled = true;

            try {
                const modeResponse = await fetch("/api/bot/mode", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    credentials: "same-origin",
                    body: JSON.stringify({
                        session_id: sessionId,
                        mode: "receptionist"
                    })
                });

                if (!modeResponse.ok) {
                    throw new Error("Unable to access receptionist.");
                }

                const response = await fetch("/api/bot/message", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    credentials: "same-origin",
                    body: JSON.stringify({
                        session_id: sessionId,
                        message: `Reschedule #${appointmentId} to ${value}`
                    })
                });

                const result = await response.json();

                if (!response.ok || result.access_denied || !result.valid) {
                    throw new Error(
                        result.reply || result.error || "Rescheduling failed."
                    );
                }

                alert(result.reply || "Appointment rescheduled.");
                window.location.reload();

            } catch (error) {
                alert(error.message);
            } finally {
                button.disabled = false;
            }
        });
    });
});