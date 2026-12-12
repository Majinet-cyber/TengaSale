// Landing layout locks: no overflow, purpose-led hero, fixed brand row,
// aligned phone cards, offer handoff, dark readable FAQ.
describe("Landing layout", () => {
  const widths = [320, 360, 390, 430, 768, 854, 860, 875, 1024, 1366, 1440];

  widths.forEach(w => {
    it(`has no horizontal overflow and nothing clipped at ${w}px`, () => {
      cy.viewport(w, 900);
      cy.visit("/");
      cy.document().then(doc => expect(doc.documentElement.scrollWidth).to.be.at.most(w));
      cy.get(".phone-card").each($card => {
        const box = $card[0].getBoundingClientRect();
        $card.find("dd, .phone-pricing__lead strong, .button, .phone-name").each((_, el) => {
          const r = el.getBoundingClientRect();
          expect(r.right, el.textContent).to.be.at.most(box.right + 0.5);
          expect(r.left, el.textContent).to.be.at.least(box.left - 0.5);
        });
      });
    });
  });

  [854, 860, 875, 1440].forEach(w => {
    it(`side-by-side phone cards share row and button lines at ${w}px`, () => {
      cy.viewport(w, 900);
      cy.visit("/");
      cy.get(".phone-card").should("have.length.at.least", 2);
      cy.get(".phone-card").then($cards => {
        const rows = [...$cards].reduce((acc, c) => { const t = Math.round(c.getBoundingClientRect().top); (acc[t] = acc[t] || []).push(c); return acc; }, {});
        Object.values(rows).filter(r => r.length > 1).forEach(row => {
          [".phone-visual", ".phone-name", ".phone-pricing__lead", ".phone-terms", ".phone-terms__total", ".phone-plan-note", ".phone-actions .button"].forEach(sel => {
            const tops = row.map(c => c.querySelector(sel).getBoundingClientRect().top);
            expect(Math.max(...tops) - Math.min(...tops), sel).to.be.at.most(2);
          });
          const bottoms = row.map(c => c.querySelector(".phone-actions .button").getBoundingClientRect().bottom);
          expect(Math.max(...bottoms) - Math.min(...bottoms)).to.be.at.most(2);
        });
      });
    });
  });

  it("hero offers equal phone and solar actions and Why Tenga follows", () => {
    cy.visit("/");
    cy.get('[data-testid="hero-explore-phones"]').should("have.attr", "href", "#phones");
    cy.get('[data-testid="hero-explore-solar"]').should("have.attr", "href", "#solar");
    cy.contains("Coming soon").should("not.exist");
    cy.get("#why").should("exist");
  });

  it("brand row always shows itel, TECNO and Samsung; an empty brand offers an enquiry", () => {
    cy.visit("/");
    ["itel", "tecno", "samsung"].forEach(k => cy.get(`[data-testid="brand-chip-${k}"]`).should("be.visible"));
    cy.get('[data-testid="brand-chip-itel"]').then($chip => {
      if ($chip.attr("data-count") === "0") {
        cy.wrap($chip).click();
        cy.get("#brandEmpty").should("be.visible").and("contain", "Ask about");
      }
    });
  });

  it("each Ask about this phone opens its own offer", () => {
    cy.visit("/");
    cy.get("[data-choose-offer]").each($b => {
      const id = $b.attr("data-choose-offer");
      cy.wrap($b).click();
      cy.get("#id_offer").should("have.value", id);
      cy.location("search").should("contain", `offer=${id}`);
    });
  });

  it("solar quote preselects the solar category", () => {
    cy.visit("/#solar");
    cy.get("#solarUses input").first().check({ force: true });
    cy.get('[data-testid="solar-quote"]').click();
    cy.get("#id_category").should("have.value", "solar_quote");
    cy.get("#id_message").invoke("val").should("contain", "Lights");
  });

  it("FAQ stays dark and readable when open", () => {
    cy.visit("/#faq");
    cy.get(".faq-item summary").first().click();
    cy.get(".faq-item[open] summary").should("have.css", "color", "rgb(244, 246, 251)");
    cy.get(".faq-item[open] summary").should("not.have.css", "background-color", "rgba(248, 250, 252, 0.9)");
  });

  it("mobile menu has Why Tenga and closes with Escape", () => {
    cy.viewport(390, 844);
    cy.visit("/");
    cy.get("#menuButton").click();
    cy.get("#navLinks").contains("Why Tenga").should("be.visible");
    cy.get("body").type("{esc}");
    cy.get("#menuButton").should("have.attr", "aria-expanded", "false").and("have.focus");
  });
});
