// Show a live word count under PsyNet's text box.
export function activate({ root, psynet }) {
  const { minWords, maxWords } = psynet.pageConfig;
  const box = root.querySelector("#text-input");
  const count = document.createElement("p");
  count.id = "word-count";
  count.className = "text-center";
  root.querySelector("#text-input-container").after(count);

  function update() {
    const n = box.value.split(/\s+/).filter(Boolean).length;
    let note = "";
    if (n < minWords) note = `: ${minWords - n} more needed`;
    if (n > maxWords) note = `: ${n - maxWords} too many`;
    count.textContent = `${n} words (${minWords} to ${maxWords})${note}`;
  }
  box.addEventListener("input", update);
  update();
}
