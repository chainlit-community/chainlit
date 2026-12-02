describe('Custom Element with zod', () => {
  it('gets zod 4 from "zod"', () => {
    cy.get('#zod-v4').should('have.text', 'valid: true, code: invalid_format');
  });

  it('gets the zod 3 API from "zod/v3"', () => {
    cy.get('#zod-v3').should('have.text', 'errors: 1, message: not a number');
  });
});
