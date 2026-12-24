export function activate({root, psynet}) {
    const error = root.querySelector(".picnic-error");

    function showError(message) {
        error.textContent = message;
        error.scrollIntoView({block: "nearest"});
    }

    function validate() {
        error.textContent = "";
        const ruleDict = {};
        let nChecked = 0;
        root.querySelectorAll("input").forEach(function (element) {
            if (element.checked) {
                nChecked += 1;
            }
            ruleDict[element.id] = {
                "checked": element.checked,
                "rule": element.value
            };
        });
        if (nChecked > 0) {
            psynet.nextPage(ruleDict);
        } else {
            showError("Check at least one box to continue.");
        }
    }

    function handleChange(event) {
        if (event.target.value === "none") {
            root.querySelectorAll(".rules").forEach(function (element) {
                element.checked = false;
            });
        } else {
            root.querySelector("#none").checked = false;
        }
    }

    const submitButton = root.querySelector("#rate-submit");
    root.addEventListener("change", handleChange);
    submitButton.addEventListener("click", validate);
}
