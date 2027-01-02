export function activate() {
  const title = document.getElementById("title");
  const button = document.getElementById("answer");
  let response = null;
  button.addEventListener("click", () => response.answer("done"));
  return {
    update(trial) {
      response = trial.response;
      title.textContent = trial.contents.title;
    },
  };
}
