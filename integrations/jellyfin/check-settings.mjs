// Run the same configuration controller Jellyfin Web loads, with a test ApiClient.
import assert from 'node:assert/strict';
import setup from './Factrack/Web/settings.js';

const fields = new Map();
function field(name) {
    if (!fields.has(name)) {
        const handlers = {};
        fields.set(name, {value: '', focus() { this.focused = true; },
            addEventListener(event, listener) { handlers[event] = listener; },
            fire(event) { return handlers[event]({ preventDefault() {} }); }});
    }
    return fields.get(name);
}
let saved = { Source: 'Off', Server: '', Level: 'medium' };
let fail = false;
globalThis.window = { ApiClient: {
    async getPluginConfiguration() { return { ...saved }; },
    async updatePluginConfiguration(id, body) {
        if (fail) throw new Error();
        saved = body;
    }
}};
const view = field('view');
view.querySelector = field;
setup(view);
await view.fire('viewshow');
const source = field('#ftSource'), server = field('#ftServer'), status = field('[role=status]');
assert.equal(source.value, 'Off');
assert.ok(field('#ftPrivate').hidden && field('#ftCommunity').hidden);
source.value = 'Community';
source.fire('change');
assert.ok(!field('#ftCommunity').hidden && server.disabled);
await field('form').fire('submit');
assert.equal(saved.Source, 'Community');
source.value = 'Server';
source.fire('change');
assert.ok(server.required && !server.disabled && field('#ftCommunity').hidden);
server.value = 'https://example.org/library?token=test';
await field('form').fire('submit');
assert.equal(saved.Source, 'Community');
assert.ok(server.focused);
server.value = 'http://factrack:8642/subpath';
fail = true;
await field('form').fire('submit');
assert.equal(saved.Source, 'Community');
assert.ok(!field('fieldset').disabled && status.textContent.includes('try again'));
fail = false;
await field('form').fire('submit');
assert.equal(saved.Server, server.value);
assert.equal(saved.Source, 'Server');
console.log('PASS configuration choices, address validation, failed save and retry');
