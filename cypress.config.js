const { defineConfig } = require("cypress");

module.exports = defineConfig({
  e2e: {
    baseUrl: "http://localhost:8000",
    viewportWidth: 390,
    viewportHeight: 844,
    defaultCommandTimeout: 8000,
    requestTimeout: 10000,
    specPattern: "cypress/e2e/**/*.cy.{js,jsx,ts,tsx}",
    supportFile: "cypress/support/e2e.js",
    screenshotsFolder: "cypress/screenshots",
    videosFolder: "cypress/videos",
    video: false,
    // Keep committed reference screenshots; runs only overwrite their own files.
    trashAssetsBeforeRuns: false,
    env: {
      // Local demo users from `python manage.py seed_tengasale_users`
      // (development only; override with CYPRESS_* env vars).
      UNDERWRITER_USER: "underwriter1",
      UNDERWRITER_PASS: "demo12345",
      MERCHANT_USER: "merchant1",
      MERCHANT_PASS: "demo12345",
      HQ_USER: "hq_admin",
      HQ_PASS: "demo12345",
      DEMO_CONTRACT: "TS-MW-00000001",
      DEMO_PAYG: "TSG000001",
    },
  },
});
