// Landing motion locks: the lock demo and regional map start on their own,
// advance on one timebase, stop offscreen, honour pause and reduced motion.
describe("Landing automatic motion", () => {
  const motion = win => win.tengaLandingMotion;

  it("lock demo runs a full cycle untouched with one pause control", () => {
    cy.viewport(1440, 900);
    cy.visit("/");
    cy.get("#lockSim").scrollIntoView();
    cy.get("#lockSim button").should("have.length", 1); // only the pause icon
    const seen = new Set();
    const watch = n => {
      if (n === 0) return;
      cy.get("#lockSim").invoke("attr", "data-state").then(s => seen.add(s));
      cy.wait(1000).then(() => watch(n - 1));
    };
    watch(17);
    cy.then(() => {
      ["use", "reminder", "overdue", "paying", "confirmed", "restored"].forEach(s => expect([...seen]).to.include(s));
    });
    cy.get("#simPause").click().should("have.attr", "aria-pressed", "true");
    cy.window().then(win => {
      const at = motion(win).phone.ms;
      cy.wait(1500).then(() => expect(motion(win).phone.ms).to.equal(at));
    });
    cy.get("#simPause").click().should("have.attr", "aria-pressed", "false");
  });

  it("demo stops offscreen", () => {
    cy.visit("/");
    cy.get("#lockSim").scrollIntoView();
    cy.wait(1200);
    cy.get("#faq").scrollIntoView();
    cy.window().then(win => {
      const at = motion(win).phone.ms;
      cy.wait(1500).then(() => expect(motion(win).phone.ms - at).to.be.lessThan(120));
    });
  });

  it("map tours Malawi → Zambia → Zimbabwe → Kenya with values", () => {
    cy.viewport(860, 900);
    cy.visit("/");
    cy.get("#marketMap").scrollIntoView();
    cy.get("#mkName").should("have.text", "Malawi");
    cy.get("#mkWeb").should("have.text", "19%");
    cy.get("#mkPower").should("have.text", "15.6%");
    cy.get("#mkName", { timeout: 9000 }).should("have.text", "Zambia");
    cy.get("#mkPower").should("have.text", "53.6%");
    cy.get("#mkName", { timeout: 9000 }).should("have.text", "Zimbabwe");
    cy.get("#mkName", { timeout: 9000 }).should("have.text", "Kenya");
    ["Malawi", "Zambia", "Zimbabwe", "Kenya"].forEach(n => cy.get(".market-map .cityname").contains(n).should("be.visible"));
  });

  it("choosing a country holds the tour until resumed", () => {
    cy.visit("/");
    cy.get("#marketMap").scrollIntoView();
    cy.get('.countrybar [data-market="kenya"]').click();
    cy.get("#mkName").should("have.text", "Kenya");
    cy.get("#mapPause").should("have.attr", "aria-pressed", "true");
    cy.wait(8000);
    cy.get("#mkName").should("have.text", "Kenya");
  });

  it("reduced motion shows a still frame and no pause icons", () => {
    cy.visit("/", { onBeforeLoad(win) { cy.stub(win, "matchMedia").callsFake(q => ({ matches: q.includes("reduce"), media: q, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} })); } });
    cy.get("#simCaption").should("have.text", "Reminder → Lock → Payment → Access restored");
    cy.get("#simPause").should("not.be.visible");
  });
});
