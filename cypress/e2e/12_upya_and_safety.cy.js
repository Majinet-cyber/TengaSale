/**
 * Upya source-of-truth pages and foolproof-form guardrails (mobile, 360px).
 *
 * Runs against a local server with NO Upya credentials, which is also the
 * state of a fresh deployment: pages must say so plainly and never show
 * invented figures. Nothing here calls Upya, Airtel or PayChangu.
 */
describe("Upya pages — HQ, mobile", () => {
  beforeEach(() => {
    cy.viewport(360, 800);
    cy.loginAsHQ();
  });

  it("portfolio says there is no data instead of showing MWK 0", () => {
    cy.visit("/hq/portfolio/upya/");
    cy.get('[data-testid="portfolio-empty"]').should("be.visible").and("contain", "No portfolio data yet");
    cy.get('[data-testid="collected-today"]').should("not.exist");
    cy.get("main").invoke("text").should("not.match", /MWK\s*0\b/);
    cy.get('[data-testid="portfolio-empty"] a.tl-btn').should("have.attr", "href", "/hq/integrations/upya/");
  });

  it("connection page explains what is missing in plain words and cannot refresh", () => {
    cy.visit("/hq/integrations/upya/");
    cy.get('[data-testid="upya-not-configured"]').should("be.visible").and("contain", "Upya isn't connected yet");
    cy.get('[data-testid="refresh-now"]').should("be.disabled");
    cy.contains("Refreshing only reads from Upya").should("be.visible");
  });

  it("is one tap away in the mobile More sheet", () => {
    cy.visit("/tengasale/hq/");
    cy.get("[data-hq-more-open]").click();
    cy.get('[data-testid="more-upya"]').should("be.visible").and("have.attr", "href", "/hq/portfolio/upya/");
  });

  it("is listed in the desktop tool directory", () => {
    cy.viewport(1280, 900);
    cy.visit("/tengasale/hq/");
    cy.get("#hq-all-tools summary").click();
    cy.get("#hq-all-tools").contains("a", "Portfolio (from Upya)").should("have.attr", "href", "/hq/portfolio/upya/");
    cy.get("#hq-all-tools").contains("a", "Upya connection").should("have.attr", "href", "/hq/integrations/upya/");
  });
});

describe("Upya pages are HQ-only", () => {
  it("merchant and underwriter are turned away", () => {
    [() => cy.loginAsMerchant(), () => cy.loginAsUnderwriter()].forEach((login) => {
      login();
      ["/hq/portfolio/upya/", "/hq/integrations/upya/"].forEach((path) => {
        cy.request({ url: path, followRedirect: false, failOnStatusCode: false }).its("status").should("be.oneOf", [302, 403]);
      });
    });
  });

  it("the Upya webhook refuses unauthenticated calls", () => {
    cy.request({
      method: "POST", url: "/integrations/upya/webhook/", body: [{ eventType: "ContractEvent" }],
      failOnStatusCode: false,
    }).its("status").should("be.oneOf", [401, 503]);
  });
});

describe("Double-submit guard", () => {
  it("a second tap on a protected form does nothing while the first is in flight", () => {
    cy.viewport(360, 800);
    cy.loginAsHQ();
    cy.visit("/tengasale/hq/");
    cy.window().then((win) => {
      const doc = win.document;
      const form = doc.createElement("form");
      form.setAttribute("data-single-submit", "");
      form.setAttribute("action", "javascript:void(0)");
      form.innerHTML = '<button type="submit" name="decision" value="approve" id="guarded">Approve</button>';
      doc.querySelector("main").prepend(form);
      const cancelled = [];
      form.addEventListener("submit", (e) => { cancelled.push(e.defaultPrevented); });
      cy.get("#guarded").scrollIntoView().click();
      cy.get("#guarded").should("be.disabled").and("have.attr", "aria-busy", "true").then(() => {
        form.requestSubmit();
        expect(cancelled, "first submit goes through, the repeat is cancelled").to.deep.eq([false, true]);
      });
    });
  });
});
