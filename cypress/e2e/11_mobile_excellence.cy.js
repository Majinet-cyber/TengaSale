/**
 * Mobile-first guardrails, every role, every width Tenga's users actually have.
 *
 *  - No horizontal scrolling at 320–430px phones, 768px tablets, desktop.
 *  - Primary actions are at least 44px tall (thumb-sized).
 *  - No developer jargon (setting names, tracebacks) on user-facing pages.
 *
 * Screenshots at 360px and 390px land in cypress/screenshots/ for review.
 * Run against a local server seeded with seed_tengasale_users + seed_portal_demo.
 */
const WIDTHS = [320, 360, 375, 390, 412, 430, 768, 1280];
const SHOT_WIDTHS = [360, 390];

const PAGES = {
  public: ["/", "/accounts/login/", "/pay/"],
  hq: ["/tengasale/hq/", "/hq/portfolio/upya/", "/hq/integrations/upya/", "/tengasale/hq/devices/"],
  merchant: ["/tengasale/merchant/", "/earnings/"],
  underwriter: ["/sales/", "/sales/applications/"],
};

const LOGIN = {
  hq: () => cy.loginAsHQ(),
  merchant: () => cy.loginAsMerchant(),
  underwriter: () => cy.loginAsUnderwriter(),
};

const DEV_JARGON = [/Traceback \(most recent call last\)/, /REQUIRE_DIDIT_KYC_BEFORE_APPROVAL/, /\bNoneType\b/, /OperationalError/];

function assertNoHorizontalOverflow(label) {
  cy.document().then((doc) => {
    const root = doc.documentElement;
    const overflow = root.scrollWidth - root.clientWidth;
    if (overflow > 1) {
      const offenders = [...doc.querySelectorAll("body *")]
        .filter((el) => el.getBoundingClientRect().right > root.clientWidth + 1)
        .slice(0, 5)
        .map((el) => `${el.tagName.toLowerCase()}.${String(el.className).split(" ").slice(0, 2).join(".")}`);
      throw new Error(`${label}: page is ${overflow}px wider than the screen. Widest: ${offenders.join(", ")}`);
    }
  });
}

function slug(path) {
  return path.replace(/[^a-z0-9]+/gi, "_").replace(/^_|_$/g, "") || "home";
}

Object.entries(PAGES).forEach(([role, paths]) => {
  describe(`Mobile-first guardrails — ${role}`, () => {
    beforeEach(() => {
      if (LOGIN[role]) LOGIN[role]();
    });

    paths.forEach((path) => {
      it(`${path} fits every screen without sideways scrolling`, () => {
        WIDTHS.forEach((width) => {
          cy.viewport(width, width >= 768 ? 1024 : 800);
          cy.visit(path);
          cy.get("body").should("be.visible");
          assertNoHorizontalOverflow(`${role} ${path} @${width}px`);
          if (SHOT_WIDTHS.includes(width)) {
            cy.screenshot(`after/${role}_${slug(path)}_${width}`, { capture: "viewport", overwrite: true });
          }
        });
      });

      it(`${path} shows no developer jargon`, () => {
        cy.visit(path);
        cy.get("body").invoke("text").then((text) => {
          DEV_JARGON.forEach((pattern) => expect(text, `${path} contains ${pattern}`).not.to.match(pattern));
        });
      });
    });
  });
});

describe("Touch targets on the Upya pages", () => {
  beforeEach(() => cy.loginAsHQ());

  ["/hq/integrations/upya/", "/hq/portfolio/upya/"].forEach((path) => {
    it(`${path} buttons and back links are at least 44px`, () => {
      cy.viewport(360, 800);
      cy.visit(path);
      cy.get(".tl-btn, .tl-back").each(($el) => {
        expect($el[0].getBoundingClientRect().height, $el.text().trim() || "back").to.be.at.least(44);
      });
    });
  });
});
