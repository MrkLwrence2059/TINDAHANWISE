const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'js', 'app.js'), 'utf8');

function loadPage({ total = '₱ 35.00', payment = true, change = true } = {}) {
    const handlers = {};
    const input = { value: '', addEventListener: (event, handler) => { handlers[event] = handler; } };
    const display = { textContent: '₱ 0.00' };
    const classes = new Set();
    const elements = {
        mobileMenuButton: { addEventListener: (event, handler) => { handlers.menu = handler; } },
        sidebar: { classList: { toggle: (name) => classes.has(name) ? classes.delete(name) : classes.add(name) } },
        'change-display': change ? display : null,
    };
    const document = {
        addEventListener: (event, handler) => handler(),
        getElementById: (id) => elements[id] || null,
        querySelector: (selector) => selector === 'input[name="amount_received"]'
            ? (payment ? input : null) : { textContent: total },
    };
    vm.runInNewContext(source, { document });
    return { handlers, input, display, classes };
}

test('change updates as payment changes for a 35-peso cart', () => {
    const page = loadPage();
    for (const [payment, expected] of [['50', '₱ 15.00'], ['100', '₱ 65.00'], ['35', '₱ 0.00'], ['20', '₱ 0.00'], ['', '₱ 0.00'], ['50.50', '₱ 15.50']]) {
        page.input.value = payment;
        page.handlers.input();
        assert.equal(page.display.textContent, expected);
    }
});

test('change calculation handles grouped totals and centavos', () => {
    const page = loadPage({ total: '₱ 1,035.25' });
    page.input.value = '1100';
    page.handlers.input();
    assert.equal(page.display.textContent, '₱ 64.75');
});

test('mobile menu still works on pages without payment fields', () => {
    const page = loadPage({ payment: false });
    page.handlers.menu();
    assert.equal(page.classes.has('open'), true);
    page.handlers.menu();
    assert.equal(page.classes.has('open'), false);
});

test('missing change display does not throw', () => {
    const page = loadPage({ change: false });
    assert.doesNotThrow(() => page.handlers.input());
});
