export default function (view) {
    const id = '4db70a02-4662-46e1-9602-ed8b31d5e9fd';
    const get = selector => view.querySelector(selector);
    const source = get('#ftSource'), level = get('#ftLevel'), server = get('#ftServer');
    const form = get('form'), fields = get('fieldset'), status = get('[role=status]');
    function update() {
        get('#ftCommunity').hidden = source.value !== 'Community';
        get('#ftPrivate').hidden = server.disabled = source.value !== 'Server';
        server.required = !server.disabled;
        status.textContent = '';
    }
    source.addEventListener('change', update);
    view.addEventListener('viewshow', async () => {
        fields.disabled = true;
        try {
            const config = await window.ApiClient.getPluginConfiguration(id);
            source.value = config.Source || 'Off';
            level.value = config.Level || 'medium';
            server.value = config.Server || '';
            update();
            fields.disabled = false;
        } catch {
            status.textContent = 'Could not load your settings. Reopen this page to try again.';
        }
    });
    form.addEventListener('submit', async e => {
        e.preventDefault();
        if (source.value === 'Server') {
            try {
                const url = new URL(server.value.trim());
                if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
                    url.search || url.hash) throw new Error();
            } catch {
                status.textContent = 'Use an HTTP or HTTPS server address without credentials, a query or a fragment.';
                server.focus();
                return;
            }
        }
        fields.disabled = true;
        status.textContent = 'Saving…';
        try {
            await window.ApiClient.updatePluginConfiguration(id, {
                Source: source.value, Level: level.value, Server: server.value.trim()
            });
            status.textContent = source.value === 'Off' ? 'Saved. Factrack searches are off.' : 'Saved. Try searching for subtitles on a title.';
        } catch {
            status.textContent = 'Could not save your choices. Please try again.';
        } finally {
            fields.disabled = false;
        }
    });
}
