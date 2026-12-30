"use strict";

async function api(path, options) {
  const response = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(result.error || `Request failed (${response.status}).`);
  }
  return result;
}

function showMessage(form, message, isError) {
  let output = form.querySelector("[data-backend-message]");
  if (!output) {
    output = document.createElement("p");
    output.dataset.backendMessage = "true";
    output.setAttribute("role", isError ? "alert" : "status");
    form.append(output);
  }
  output.textContent = message;
  output.className = isError ? "backend-error" : "backend-success";
}

function formValues(form) {
  return new FormData(form);
}

function setText(id, value) {
  const element = document.getElementById(id);
  if (element) element.textContent = value || "—";
}

function readableDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function smsMessage(result) {
  if (result.sms_status === "not_configured") {
    return `Saved, but SMS was not sent. Add TERMII_API_KEY and TERMII_SENDER_ID to enable delivery. ${result.recipient_count} student(s) can still view this in-app.`;
  }
  if (result.sms_status === "failed" || result.sms_status === "partial") {
    return `Saved with SMS status “${result.sms_status}”: Termii accepted ${result.accepted_count} of ${result.recipient_count} messages. Check Render logs and Termii before retrying.`;
  }
  if (result.sms_status === "accepted") {
    return `Saved. Termii accepted the message batch for ${result.accepted_count} student(s); this does not confirm handset delivery.`;
  }
  return `Saved. No students matched this alert.`;
}

function appendCell(row, value) {
  const cell = document.createElement("td");
  cell.textContent = value == null ? "" : String(value);
  row.append(cell);
}

function fillHistory(type, bodyId) {
  api(`/api/admin/notifications?type=${encodeURIComponent(type)}`)
    .then(({ notifications }) => {
      const body = document.getElementById(bodyId);
      if (!body) return;
      body.replaceChildren();
      notifications.forEach((item) => {
        const row = document.createElement("tr");
        appendCell(row, `${type === "academic" ? "CA" : "EA"}${String(item.id).padStart(3, "0")}`);
        if (type === "academic") {
          appendCell(row, item.announcement_date);
          appendCell(row, item.target_details);
        } else {
          appendCell(row, item.title);
          appendCell(row, item.target_type);
          appendCell(row, item.target_details);
        }
        appendCell(row, readableDate(item.created_at));
        appendCell(row, item.recipient_count);
        appendCell(row, item.sms_status);
        const action = document.createElement("td");
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = "View Details";
        button.addEventListener("click", () => {
          window.alert(`${item.title}\n${item.body}\n\nSMS status: ${item.sms_status}`);
        });
        action.append(button);
        row.append(action);
        body.append(row);
      });
      if (notifications.length === 0) {
        const row = document.createElement("tr");
        const cell = document.createElement("td");
        cell.colSpan = type === "academic" ? 7 : 8;
        cell.textContent = "No notifications yet.";
        row.append(cell);
        body.append(row);
      }
    })
    .catch((error) => console.error("Could not load notification history:", error));
}

function wireAuthentication() {
  const registration = document.querySelector("form[data-student-registration]");
  if (registration) {
    registration.addEventListener("submit", async (event) => {
      event.preventDefault();
      const values = formValues(registration);
      const courses = String(values.get("courses") || "")
        .split(/\r?\n/)
        .map((course) => course.trim())
        .filter(Boolean);
      if (values.get("password") !== values.get("confirm-password")) {
        showMessage(registration, "The passwords do not match.", true);
        return;
      }
      try {
        await api("/api/auth/register", {
          method: "POST",
          body: JSON.stringify({
            name: values.get("fullname"),
            matric_number: values.get("matric-number"),
            phone: values.get("phone-number"),
            department: values.get("department"),
            level: values.get("level"),
            course_count: values.get("course-count"),
            courses,
            password: values.get("password"),
          }),
        });
        showMessage(registration, "Account created. You can now sign in.", false);
        registration.reset();
      } catch (error) {
        showMessage(registration, error.message, true);
      }
    });
  }

  const studentLogin = document.querySelector("form[data-student-login]");
  if (studentLogin) {
    studentLogin.addEventListener("submit", async (event) => {
      event.preventDefault();
      const values = formValues(studentLogin);
      try {
        const result = await api("/api/auth/login", {
          method: "POST",
          body: JSON.stringify({
            name: values.get("student_name"),
            matric_number: values.get("matric_number"),
            password: values.get("password"),
          }),
        });
        window.location.assign(result.redirect);
      } catch (error) {
        showMessage(studentLogin, error.message, true);
      }
    });
  }

  const adminLogin = document.querySelector("form[data-admin-login]");
  if (adminLogin) {
    adminLogin.addEventListener("submit", async (event) => {
      event.preventDefault();
      const values = formValues(adminLogin);
      try {
        const result = await api("/api/auth/admin/login", {
          method: "POST",
          body: JSON.stringify({
            name: values.get("admin_name"),
            serial_number: values.get("admin_serial_number"),
            phone: values.get("admin_phone_number"),
            password: values.get("admin_password"),
          }),
        });
        window.location.assign(result.redirect);
      } catch (error) {
        showMessage(adminLogin, error.message, true);
      }
    });
  }
}

function wireAdminPages() {
  const dashboard = document.getElementById("total-students");
  if (dashboard) {
    api("/api/admin/dashboard")
      .then(({ admin, counts }) => {
        setText("total-students", counts.students);
        setText("academic-notifications-count", counts.academic);
        setText("emergency-alerts-count", counts.emergency);
        setText("admin-full-name", admin.name);
        setText("admin-username", admin.identifier);
        setText("admin-phone", admin.phone);
        setText("admin-registration-number", admin.identifier);
        setText("admin-department", admin.department);
      })
      .catch((error) => console.error("Could not load admin dashboard:", error));
  }

  const academicForm = document.getElementById("academic-announcement-form");
  if (academicForm) {
    api("/api/admin/courses")
      .then(({ courses }) => {
        const courseRows = academicForm.querySelector("fieldset:first-of-type tbody");
        const scheduleRows = academicForm.querySelector("fieldset:nth-of-type(2) tbody");
        if (!courseRows || !scheduleRows) return;
        courseRows.replaceChildren();
        scheduleRows.replaceChildren();
        courses.forEach(({ code, title }) => {
          const courseRow = document.createElement("tr");
          const selectCell = document.createElement("td");
          const checkbox = document.createElement("input");
          checkbox.type = "checkbox";
          checkbox.name = "selected-courses[]";
          checkbox.value = code;
          checkbox.setAttribute("aria-label", `Select ${code}`);
          selectCell.append(checkbox);
          courseRow.append(selectCell);
          appendCell(courseRow, code);
          appendCell(courseRow, title);
          appendCell(courseRow, "—");
          appendCell(courseRow, "—");
          courseRows.append(courseRow);

          const scheduleRow = document.createElement("tr");
          appendCell(scheduleRow, code);
          appendCell(scheduleRow, title);
          [
            ["date", "date"],
            ["time", "time"],
            ["venue", "text"],
          ].forEach(([field, type]) => {
            const cell = document.createElement("td");
            const input = document.createElement("input");
            input.type = type;
            input.name = `${field === "date" ? "class-date" : field === "time" ? "class-time" : "venue"}-${code.toLowerCase()}`;
            input.setAttribute("aria-label", `${field} for ${code}`);
            cell.append(input);
            scheduleRow.append(cell);
          });
          scheduleRows.append(scheduleRow);
        });
      })
      .catch((error) => console.error("Could not load registered courses:", error));

    academicForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const values = formValues(academicForm);
      const courses = values.getAll("selected-courses[]");
      const schedules = {};
      courses.forEach((code) => {
        const key = code.toLowerCase();
        schedules[code] = {
          date: values.get(`class-date-${key}`),
          time: values.get(`class-time-${key}`),
          venue: values.get(`venue-${key}`),
        };
      });
      try {
        const result = await api("/api/admin/announcements", {
          method: "POST",
          body: JSON.stringify({
            announcement_date: values.get("announcement-date"),
            courses,
            schedules,
          }),
        });
        showMessage(academicForm, smsMessage(result), result.sms_status !== "accepted");
      } catch (error) {
        showMessage(academicForm, error.message, true);
      }
    });
  }

  const emergencyForm = document.getElementById("emergency-alert-form");
  if (emergencyForm) {
    const previousSelect = document.getElementById("previous-notification");
    if (previousSelect) {
      api("/api/admin/academic-recipients")
        .then(({ notifications }) => {
          previousSelect.replaceChildren(new Option("Select Previous Notification", ""));
          notifications.forEach((item) => {
            previousSelect.add(new Option(
              `CA${String(item.id).padStart(3, "0")} - ${item.announcement_date} (${item.recipient_count} recipients)`,
              item.id,
            ));
          });
        })
        .catch((error) => console.error("Could not load recipient options:", error));
    }

    emergencyForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const values = formValues(emergencyForm);
      const target = values.get("emergency-target");
      const targetDetail = target === "department"
        ? values.get("target-department")
        : target === "previous-recipients"
          ? values.get("previous-notification")
          : "";
      try {
        const result = await api("/api/admin/emergency-alerts", {
          method: "POST",
          body: JSON.stringify({
            title: values.get("emergency-title"),
            message: values.get("emergency-message"),
            target_type: target,
            target_detail: targetDetail,
          }),
        });
        showMessage(emergencyForm, smsMessage(result), result.sms_status !== "accepted");
        emergencyForm.reset();
      } catch (error) {
        showMessage(emergencyForm, error.message, true);
      }
    });
  }

  if (document.getElementById("academic-history")) {
    fillHistory("academic", "academic-history-rows");
  }
  if (document.getElementById("emergency-history")) {
    fillHistory("emergency", "emergency-history-rows");
  }
}

function wireStudentPages() {
  if (document.getElementById("student-full-name")) {
    api("/api/student/dashboard")
      .then(({ student, courses }) => {
        setText("student-full-name", student.name);
        setText("matric-number", student.identifier);
        setText("phone-number", student.phone);
        setText("student-department", student.department);
        setText("student-level", `${student.level} Level`);
        const tableBody = document.getElementById("registered-courses");
        if (tableBody) {
          tableBody.replaceChildren();
          courses.forEach((code, index) => {
            const row = document.createElement("tr");
            appendCell(row, index + 1);
            appendCell(row, code);
            appendCell(row, "—");
            appendCell(row, "—");
            appendCell(row, "—");
            tableBody.append(row);
          });
        }
      })
      .catch((error) => console.error("Could not load student dashboard:", error));
  }

  if (document.getElementById("notification-history")) {
    api("/api/student/notifications")
      .then(({ notifications }) => {
        const section = document.getElementById("notification-history");
        const overview = document.getElementById("notification-overview");
        const emergencyCount = notifications.filter((item) => item.type === "emergency").length;
        setText("total-notifications", notifications.length);
        setText("emergency-notifications", emergencyCount);
        notifications.forEach((item) => {
          const article = document.createElement("article");
          const heading = document.createElement("h3");
          heading.textContent = item.title;
          const text = document.createElement("p");
          text.textContent = item.body;
          const date = document.createElement("p");
          date.textContent = `${readableDate(item.created_at)} · ${item.type}`;
          article.append(heading, text, date);
          section.append(article);
        });
        if (notifications.length === 0) {
          const empty = document.createElement("p");
          empty.textContent = "You do not have any notifications yet.";
          section.append(empty);
        }
        if (!overview) console.warn("Notification overview section was not found.");
      })
      .catch((error) => console.error("Could not load student notifications:", error));
  }
}

function wireLogout() {
  document.querySelectorAll('a[href="login.html"], a[href="admin-login.html"]').forEach((link) => {
    if (!/logout/i.test(link.textContent || "")) return;
    link.addEventListener("click", async (event) => {
      event.preventDefault();
      try {
        await api("/api/auth/logout", { method: "POST", body: "{}" });
      } finally {
        window.location.assign(link.href);
      }
    });
  });
}

document.addEventListener("DOMContentLoaded", () => {
  wireAuthentication();
  wireAdminPages();
  wireStudentPages();
  wireLogout();
});
