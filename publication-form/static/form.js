const form = document.querySelector("#publication-form");

if (form) {
  const rows = document.querySelector("#artifact-rows");
  const template = document.querySelector("#artifact-template");
  const add = document.querySelector("#add-artifact");
  const publish = document.querySelector("#publish");

  add.addEventListener("click", () => {
    const row = template.content.cloneNode(true);
    const name = row.querySelector("[name=artifact_label]");
    rows.append(row);
    name.focus();
  });

  rows.addEventListener("click", (event) => {
    const remove = event.target.closest(".remove-artifact");
    if (remove) {
      remove.closest(".artifact").remove();
      add.focus();
    }
  });

  form.addEventListener("submit", (event) => {
    if (publish.disabled) {
      event.preventDefault();
      return;
    }
    publish.disabled = true;
    publish.textContent = "Submitting…";
  });

  window.addEventListener("pageshow", () => {
    publish.disabled = false;
    publish.textContent = "Publish entry";
  });
}
