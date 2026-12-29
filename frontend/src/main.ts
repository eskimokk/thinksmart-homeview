import { createPinia } from "pinia";
import { createApp } from "vue";
import App from "./App.vue";
import "./index.css";
import { installTouchTapRecovery } from "./utils/touchTapRecovery";

// Enable CSS :hover styles only when a real mouse pointer is active,
// preventing sticky hover highlights on touchscreens (Wayland/WebKitGTK & mobile).
const rootEl = document.documentElement;
let lastTouchAt = 0;
const markTouch = () => {
  lastTouchAt = Date.now();
  rootEl.classList.remove("can-hover");
};
window.addEventListener("touchstart", markTouch, { capture: true, passive: true });
window.addEventListener(
  "pointerdown",
  (e) => {
    if (e.pointerType === "mouse") {
      if (Date.now() - lastTouchAt > 800) rootEl.classList.add("can-hover");
    } else {
      markTouch();
    }
  },
  { capture: true, passive: true },
);
window.addEventListener(
  "pointermove",
  (e) => {
    if (e.pointerType === "mouse" && Date.now() - lastTouchAt > 800) {
      rootEl.classList.add("can-hover");
    }
  },
  { capture: true, passive: true },
);

installTouchTapRecovery(window);

const app = createApp(App);
app.use(createPinia());
app.mount("#app");
