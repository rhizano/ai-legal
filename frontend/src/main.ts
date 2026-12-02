import { createApp } from "vue";
import PrimeVue from "primevue/config";
import Aura from "@primeuix/themes/aura";
import ToastService from "primevue/toastservice";
import ConfirmationService from "primevue/confirmationservice";
import Tooltip from "primevue/tooltip";

import App from "./App.vue";
import { router } from "./router";

import "primeicons/primeicons.css";
import "./assets/styles.css";

const app = createApp(App);

app.use(router);
app.use(PrimeVue, {
  theme: {
    preset: Aura,
    options: {
      darkModeSelector: ".app-dark",
      cssVariables: {
        light: {
          primary: { 50: '#f0f9f5', 100: '#dcf0e7', 200: '#b8e1ce', 300: '#94d2b5', 400: '#70c39c', 500: '#1B5E3B', 600: '#155E3E', 700: '#0f5236', 800: '#0a462e', 900: '#053a26', 950: '#021817' },
        },
        dark: {
          primary: { 50: '#f0f9f5', 100: '#dcf0e7', 200: '#b8e1ce', 300: '#94d2b5', 400: '#70c39c', 500: '#1B5E3B', 600: '#155E3E', 700: '#0f5236', 800: '#0a462e', 900: '#053a26', 950: '#021817' },
        }
      }
    },
  },
});
app.use(ToastService);
app.use(ConfirmationService);
app.directive("tooltip", Tooltip);

app.mount("#app");
