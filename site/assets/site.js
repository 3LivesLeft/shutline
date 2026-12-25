// The page works without this file. It only adds the Copy button.
const button = document.getElementById("copy");
if (navigator.clipboard) {
    button.hidden = false;
    button.addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(document.getElementById("repo").textContent);
            button.textContent = "Copied";
        } catch {
            button.textContent = "Select it";
            getSelection().selectAllChildren(document.getElementById("repo"));
        }
        setTimeout(() => { button.textContent = "Copy"; }, 2000);
    });
}
