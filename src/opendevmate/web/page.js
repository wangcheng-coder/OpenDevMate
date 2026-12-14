document.getElementById("refresh").addEventListener("click", () => run(() => api("/api/dashboard")));
document.getElementById("create").addEventListener("click", () => run(() => api("/api/projects", {
  method: "POST",
  headers: {"Content-Type": "application/json"},
  body: JSON.stringify({
    name: document.getElementById("name").value,
    description: document.getElementById("description").value
  })
})));
document.getElementById("projects").addEventListener("click", () => run(() => api("/api/projects")));
const uiLang = document.documentElement.lang === "en" ? "en" : "zh";
document.querySelectorAll("#task-status option").forEach((option) => {
  const label = option.getAttribute("data-" + uiLang);
  if (label) option.textContent = label;
});
document.getElementById("tasks").addEventListener("click", () => run(() => {
  const params = new URLSearchParams();
  const status = document.getElementById("task-status").value;
  const keyword = document.getElementById("task-query").value.trim();
  if (status) params.set("status", status);
  if (keyword) params.set("q", keyword);
  const query = params.toString();
  const path = "/api/projects/" + encodeURIComponent(document.getElementById("project").value) + "/tasks";
  return api(query ? path + "?" + query : path);
}));
document.getElementById("add-task").addEventListener("click", () => run(() => api("/api/projects/" + encodeURIComponent(document.getElementById("project").value) + "/tasks", {
  method: "POST",
  headers: {"Content-Type": "application/json"},
  body: JSON.stringify({title: document.getElementById("title").value, description: ""})
})));
