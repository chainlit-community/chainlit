import { submitMessage } from '../../support/testUtils';

// Leaving `/thread/X` for `/` used to race: the router's deferred navigation
// let `Thread` render once more on `/thread/X` after the chat was cleared, which
// mounted `AutoResumeThread` and re-resumed X. Whether the resume or the
// new-chat connect won was timing dependent, so each case repeats the scenario.
// https://github.com/chainlit-community/chainlit/issues/72
const ITERATIONS = 3;

const login = () => {
  cy.visit('/');
  cy.location('pathname').should('eq', '/login');
  cy.get("input[name='email']").type('alice');
  cy.get("input[name='password']").type('a');
  cy.get("button[type='submit']").click();
  cy.location('pathname', { timeout: 10000 }).should('eq', '/');
};

// Wait for the welcome before typing: it flips the composer's owner and
// remounts the input, which drops text typed in the meantime.
const startThread = (profile: string, text: string) => {
  cy.get("[data-step-type='assistant_message']").should(
    'contain',
    `Welcome to ${profile}`
  );
  submitMessage(text);
  cy.location('pathname').should('match', /\/thread\//);
  cy.get("[data-step-type='assistant_message']").should(
    'contain',
    `Echo: ${text}`
  );
};

// `/` must stay on a fresh chat; the old thread must not be replayed over it.
const assertLeftThread = (text: string, profile: string) => {
  // Give a stray resume time to land: both connects are debounced.
  // eslint-disable-next-line cypress/no-unnecessary-waiting
  cy.wait(1000);
  cy.location('pathname').should('eq', '/');
  cy.get("[data-step-type='assistant_message']").should(
    'contain',
    `Welcome to ${profile}`
  );
  cy.contains(`Echo: ${text}`).should('not.exist');
  cy.contains('Resumed:').should('not.exist');
  cy.get('[data-step-type]').should('have.length', 1);
};

describe('Leaving a thread', () => {
  beforeEach(() => {
    login();
  });

  it('does not resume the old thread after New chat', () => {
    for (let i = 0; i < ITERATIONS; i++) {
      const text = `new chat ${i}`;
      startThread('Alpha', text);

      cy.get('#new-chat-button').click();
      cy.get('#confirm').click();

      assertLeftThread(text, 'Alpha');
    }
  });

  it('does not resume the old thread after a chat profile switch', () => {
    for (let i = 0; i < ITERATIONS; i++) {
      const text = `switch ${i}`;
      const from = i % 2 === 0 ? 'Alpha' : 'Beta';
      const to = i % 2 === 0 ? 'Beta' : 'Alpha';
      startThread(from, text);

      cy.get('#chat-profiles').click();
      cy.get(`[data-test="select-item:${to}"]`).click();
      cy.get('#confirm').click();

      assertLeftThread(text, to);
      cy.get('#chat-profiles').should('contain', to);
    }
  });
});
