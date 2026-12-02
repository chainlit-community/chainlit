import { submitMessage } from '../../support/testUtils';

describe('User Env', () => {
  it('should require a value for each key', () => {
    const key = 'TEST_KEY';

    cy.get(`#${key}`).should('exist').focus();
    cy.get(`#${key}`).blur();
    cy.contains('Required').should('exist');

    cy.get('#submit-env').click();
    cy.get(`#${key}`).should('exist');
    cy.get('#chat-input').should('not.exist');
  });

  it('should be able to ask a user for required keys', () => {
    const key = 'TEST_KEY';
    const keyValue = 'TEST_VALUE';

    cy.get(`#${key}`).should('exist').type(keyValue);

    cy.get('#submit-env').should('exist').click();

    submitMessage('Hello');

    cy.get('.step').should('have.length', 2);
    cy.get('.step').eq(1).should('contain', keyValue);
  });
});
