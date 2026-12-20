// Without scripting all four figures, their captions and the player are visible.
const steps = document.querySelector(".steps");
const buttons = [...steps.querySelectorAll("button[aria-controls]")];
const scenes = buttons.map(button => document.getElementById(button.getAttribute("aria-controls")));
const video = document.querySelector("video");
const captions = video.querySelector("track");

function showScene(index) {
  scenes.forEach((scene, i) => {
    const current = i === index;
    if (!current && scene.contains(video)) video.pause();
    scene.hidden = !current;
    buttons[i].setAttribute("aria-pressed", String(current));
  });
}

function followLink() {
  const target = document.getElementById(location.hash.slice(1));
  if (target instanceof HTMLDetailsElement) target.open = true;
  const index = scenes.indexOf(target);
  if (index >= 0) {
    showScene(index);
    steps.closest("section").scrollIntoView();
  }
}

buttons.forEach((button, index) => button.addEventListener("click", () => {
  showScene(index);
  history.replaceState(null, "", `#${scenes[index].id}`);
}));
showScene(0);
steps.hidden = false;
followLink();
window.addEventListener("hashchange", followLink);
// A second visit to the same fragment does not fire hashchange.
document.querySelector('a[href="#privacy"]').addEventListener("click", () => {
  document.getElementById("privacy").open = true;
});

function updateMediaStatus() {
  document.querySelector(".media-error").hidden = !video.error;
  document.querySelector(".caption-error").hidden =
    Boolean(video.error) || captions.readyState !== HTMLTrackElement.ERROR;
}
video.addEventListener("error", updateMediaStatus);
video.addEventListener("loadeddata", updateMediaStatus);
captions.addEventListener("error", updateMediaStatus);
captions.addEventListener("load", updateMediaStatus);
updateMediaStatus();
