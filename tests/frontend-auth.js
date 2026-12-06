// Checks real frontend auth handlers without depending on SubmitEvent.submitter support.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const elements = {};
function element(id) {
  if (!elements[id]) {
    elements[id] = {
      textContent: '',
      hidden: false,
      disabled: false,
      reportValidity: () => true,
      querySelectorAll: () => [],
      replaceChildren: () => {},
      append: () => {},
      reset: () => {},
    };
  }
  return elements[id];
}

const calls = [];
const context = {
  document: {
    querySelector: element,
    createElement: () => ({
      className: '',
      textContent: '',
      innerHTML: '',
      disabled: false,
      append: () => {},
    }),
  },
  FormData: class {
    get(key) {
      if (key === 'email') return 'test@example.com';
      if (key === 'password') return 'testing-password-123';
      return '';
    }
  },
  URLSearchParams: class {
    set() {}
    toString() {
      return '';
    }
  },
  clearTimeout: () => {},
  setTimeout: () => 0,
  fetch: async (path, options) => {
    calls.push({ path, options });
    if (path.indexOf('/search') === 0 || path.indexOf('/api/bookings') === 0) {
      return { ok: true, status: 200, json: async () => [] };
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({
        access_token: 'test-token',
        expires_in: 1800,
        user: { id: 1, email: 'test@example.com' },
      }),
    };
  },
};

vm.createContext(context);
vm.runInContext(fs.readFileSync('app/static/app.js', 'utf8'), context);

(async () => {
  calls.length = 0;
  await element('#register').onclick();
  assert.strictEqual(calls[0].path, '/api/auth/register');
  assert.strictEqual(JSON.parse(calls[0].options.body).email, 'test@example.com');

  calls.length = 0;
  await element('#auth').onsubmit({ preventDefault: () => {} });
  assert.strictEqual(calls[0].path, '/api/auth/login');

  element('#auth').reportValidity = () => false;
  calls.length = 0;
  await element('#register').onclick();
  assert.strictEqual(calls.length, 0);

  console.log('PASS: registration/login select distinct endpoints without SubmitEvent.submitter; invalid input is not submitted.');
})().catch(e => {
  console.error(e);
  process.exitCode = 1;
});
