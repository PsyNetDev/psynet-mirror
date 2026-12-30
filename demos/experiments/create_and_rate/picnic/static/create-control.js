export function activate({root, psynet}) {
    const error = root.querySelector(".picnic-error");

    function showError(message) {
        error.textContent = message;
        error.scrollIntoView({block: "nearest"});
    }

    function validate() {
        error.textContent = "";
        const rule = root.querySelector("#rule").value;
        if (rule === "") {
            showError("Please enter a rule");
            return;
        } else if ((rule.split(" ").length - 1) < 3) {
            showError('Your rule must start with "The rule is:"');
            return;
        }
        const questionsObject = {};
        let success = true;
        ["difficult", "abstract", "helpful_positive", "helpful_negative"].forEach(function (id) {
            const radio = root.querySelector(`input[name="${id}"]:checked`);
            if (radio === null) {
                success = false;
            } else {
                questionsObject[id] = radio.value;
            }
        });
        if (!success) {
            showError("Please answer all questions");
            return;
        }
        psynet.nextPage({
            "rule": rule,
            "questions": questionsObject
        });
    }

    const submitButton = root.querySelector("#create-submit");
    submitButton.addEventListener("click", validate);
}
