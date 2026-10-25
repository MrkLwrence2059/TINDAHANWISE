document.addEventListener('DOMContentLoaded', () => {
    const openButton = document.getElementById('mobileMenuButton');
    const sidebar = document.getElementById('sidebar');

    if (openButton && sidebar) {
        openButton.addEventListener('click', () => {
            sidebar.classList.toggle('open');
        });
    }

    const amountInput = document.querySelector('input[name="amount_received"]');
    if (amountInput) {
        const totalLabel = document.querySelector('.summary-row strong');
        amountInput.addEventListener('input', () => {
            const raw = amountInput.value.trim().replace(/^₱\s*/, '');
            const valid = /^(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?$/.test(raw);
            const value = valid ? Number(raw.replace(/,/g, '')) : 0;
            if (totalLabel) {
                const total = Number.parseFloat(totalLabel.textContent.replace(/[^0-9.]/g, '')) || 0;
                const change = Math.max(0, value * 100 - total * 100) / 100;
                const changeDisplay = document.getElementById('change-display');
                if (changeDisplay) {
                    changeDisplay.textContent = `₱ ${change.toFixed(2)}`;
                }
            }
        });
    }
});

document.addEventListener('DOMContentLoaded', () => {
    const pricingForm = document.getElementById('pricing-form');
    if (!pricingForm || !window.fetch || !window.AbortController) return;

    const translations = window.TindahanWiseTranslations || {};
    const dictionary = translations[document.documentElement.lang] || translations;
    const text = key => dictionary[key] || key;
    const field = name => pricingForm.elements.namedItem(name);
    const byId = id => document.getElementById(id);
    const products = JSON.parse(byId('bulk-product-options').textContent);
    const price = field('selling_price');
    const quantity = field('expected_quantity');
    const results = byId('pricing-results');
    const error = byId('bulk-calculation-error');
    const status = byId('bulk-calculation-status');
    const applyForm = byId('bulk-apply-form');
    const preview = byId('bulk-preview-price');
    let priceManual = price.dataset.manual === 'true';
    let quantityManual = quantity.dataset.manual === 'true';
    let costManual = !!applyForm && byId('bulk-new-cost').dataset.manual === 'true';
    let ready = pricingForm.dataset.hasResult === 'true';
    let sequence = 0;
    let controller;
    let timer;

    function updateApply() {
        if (!applyForm) return;
        const product = products.find(item => String(item.id) === byId('bulk-apply-product').value);
        byId('bulk-apply-product-details').hidden = !product;
        byId('bulk-apply-current-cost').textContent = product ? product.cost : '—';
        byId('bulk-apply-current-price').textContent = product ? product.price : '—';
        byId('bulk-apply-stored-unit').textContent = product ? product.stored_unit : '—';
        byId('bulk-apply-unit').value = field('sale_unit').value;
        byId('bulk-unit-warning').hidden = !product || product.unit === field('sale_unit').value;
        const costChecked = byId('bulk-update-cost').checked;
        byId('bulk-new-cost').required = costChecked;
        byId('bulk-new-cost').disabled = !costChecked;
        preview.disabled = !ready || !byId('bulk-apply-product').value ||
            !byId('bulk-new-price').value.trim() || (costChecked && !byId('bulk-new-cost').value.trim());
        byId('bulk-apply-status').textContent = ready ? '' : text('bulk_apply_wait');
    }

    function updateProfitMode() {
        const mode = field('profit_mode').value;
        ['markup', 'fixed', 'margin'].forEach(name => {
            byId('bulk-' + name + '-fields').hidden = mode !== name;
            field(name === 'fixed' ? 'fixed_profit' : name + '_percent').disabled = mode !== name;
        });
        pricingForm.querySelectorAll('[data-markup]').forEach(button => {
            button.setAttribute('aria-pressed', String(button.dataset.markup === field('markup_percent').value));
        });
    }

    function updateWeightMode() {
        const mode = field('weight_mode').value;
        field('sellable_units').disabled = mode !== 'units';
        field('sellable_units').required = mode === 'units';
        ['estimated_weight', 'custom_weight', 'actual_weight', 'expected_loss'].forEach(name => {
            const input = field(name);
            input.closest('label').hidden = mode === 'units';
            // Keep the original estimate visible when correcting the measured weight.
            input.disabled = mode === 'units' ||
                (name === 'actual_weight' && mode !== 'actual') ||
                (['estimated_weight', 'custom_weight'].includes(name) && mode !== 'estimated');
        });
        field('actual_weight').required = mode === 'actual';
        field('custom_weight').required = mode === 'estimated' && field('estimated_weight').value === 'custom';
    }

    function renderFieldErrors(errors = {}) {
        pricingForm.querySelectorAll('[data-bulk-error]').forEach(output => {
            const name = output.dataset.bulkError;
            const message = errors[name] || '';
            output.textContent = message;
            output.hidden = !message;
            field(name).setAttribute('aria-invalid', String(!!message));
            field(name).setAttribute('aria-errormessage', output.id);
        });
    }

    function renderWeightResult(result) {
        const summary = byId('bulk-weight-summary');
        summary.hidden = false;
        summary.dataset.source = result.weight_mode;
        byId('bulk-weight-source').textContent = text('bulk_source_' + result.weight_mode);
        summary.querySelectorAll('[data-bulk-summary]').forEach(output => {
            const key = output.dataset.bulkSummary;
            output.textContent = result[key] + (key === 'total_batch_cost' ? '' : ' ' + text('bulk_unit_' + result.sale_unit));
        });
        byId('bulk-scenarios').hidden = !result.scenarios.length;
        result.scenarios.forEach(scenario => {
            const card = pricingForm.querySelector('[data-scenario="' + scenario.key + '"]');
            const warning = card.querySelector('[data-scenario-error]');
            warning.textContent = scenario.error || '';
            warning.hidden = !scenario.error;
            card.querySelectorAll('[data-scenario-metric]').forEach(output => {
                const key = output.dataset.scenarioMetric;
                output.textContent = scenario[key] || '—';
            });
        });
    }

    function updateUnitLabels() {
        pricingForm.querySelectorAll('[data-bulk-unit]').forEach(label => {
            label.textContent = text('bulk_unit_' + field('sale_unit').value);
        });
    }

    function clearResults() {
        byId('bulk-weight-summary').hidden = true;
        byId('bulk-scenarios').hidden = true;
        ['pricing-cost-per-unit', 'bulk-exact-price', 'bulk-suggested-price',
            'bulk-break-even-price', 'bulk-result-quantity'].forEach(id => { byId(id).textContent = '—'; });
        results.querySelectorAll('[data-bulk-metric]').forEach(output => { output.textContent = '—'; });
        ['suggested', 'manual'].forEach(key => {
            byId('bulk-' + key + '-card').dataset.status = '';
            byId('bulk-' + key + '-warning').hidden = true;
            byId('bulk-' + key + '-warning').querySelector('[data-bulk-warning]').textContent = '';
        });
        if (!priceManual) price.value = '';
        if (!quantityManual) quantity.value = '';
        if (applyForm) {
            byId('bulk-new-price').value = '';
            if (!costManual) byId('bulk-new-cost').value = '';
        }
    }

    function invalidate() {
        // Invalidate during the debounce window, not only when fetch starts.
        sequence += 1;
        window.clearTimeout(timer);
        if (controller) controller.abort();
        ready = false;
        results.setAttribute('aria-busy', 'true');
        error.hidden = true;
        error.textContent = '';
        renderFieldErrors();
        status.textContent = text('bulk_calculating');
        clearResults();
        updateApply();
        return sequence;
    }

    function renderResult(result) {
        renderWeightResult(result);
        byId('pricing-cost-per-unit').textContent = result.cost_per_unit;
        byId('bulk-exact-price').textContent = result.exact_price;
        byId('bulk-suggested-price').textContent = result.suggested_price;
        byId('bulk-break-even-price').textContent = result.break_even_price;
        byId('bulk-result-quantity').textContent = result.expected_quantity;
        results.querySelectorAll('[data-bulk-metric]').forEach(output => {
            const [group, metric] = output.dataset.bulkMetric.split('.');
            output.textContent = result[group][metric];
        });
        ['suggested', 'manual'].forEach(key => {
            const metrics = result[key];
            const warning = byId('bulk-' + key + '-warning');
            byId('bulk-' + key + '-card').dataset.status = metrics.status;
            warning.hidden = metrics.status !== 'loss' && metrics.status !== 'break_even';
            warning.querySelector('[data-bulk-warning]').textContent = metrics.warning ||
                (metrics.status === 'break_even' ? text('bulk_break_even_message') : '');
        });
        if (!priceManual) price.value = result.my_price_value;
        if (!quantityManual) quantity.value = result.expected_quantity;
        if (applyForm) {
            byId('bulk-new-price').value = result.my_price_value;
            if (!costManual) {
                byId('bulk-new-cost').value = result.cost_per_unit.replace(/^₱\s*/, '').replace(/,/g, '').trim();
            }
        }
    }

    async function estimate(requestSequence) {
        if (requestSequence !== sequence) return;
        controller = new AbortController();
        const data = new FormData(pricingForm);
        // Automatic fields are display-only; the server derives fresh defaults.
        if (!priceManual) data.set('selling_price', '');
        if (!quantityManual) data.set('expected_quantity', '');
        try {
            const response = await fetch(pricingForm.dataset.estimateUrl, {
                method: 'POST', body: data, signal: controller.signal,
                headers: { Accept: 'application/json', 'X-CSRF-Token': window.TindahanWiseCsrfToken }
            });
            const payload = await response.json();
            if (requestSequence !== sequence) return;
            if (!response.ok && response.status !== 422) throw new Error('estimate');
            if (!payload || typeof payload !== 'object' || !('result' in payload)) throw new Error('estimate');
            byId('pricing-cost-per-unit').textContent = payload.cost_per_unit || '—';
            renderFieldErrors(payload.field_errors);
            if (payload.error) {
                error.textContent = payload.error;
                error.hidden = false;
            }
            if (response.ok && payload.result && !payload.error) {
                renderResult(payload.result);
                ready = true;
                status.textContent = text('bulk_ready');
            } else {
                status.textContent = payload.error ? '' : text('bulk_waiting');
            }
        } catch (failure) {
            if (requestSequence !== sequence || failure.name === 'AbortError') return;
            ready = false;
            clearResults();
            error.textContent = text('bulk_request_failed');
            error.hidden = false;
            status.textContent = '';
        } finally {
            if (requestSequence === sequence) {
                results.setAttribute('aria-busy', 'false');
                updateApply();
            }
        }
    }

    function schedule() {
        updateWeightMode();
        updateProfitMode();
        updateUnitLabels();
        const requestSequence = invalidate();
        timer = window.setTimeout(() => estimate(requestSequence), 300);
    }

    function selectExistingProduct() {
        const product = products.find(item => String(item.id) === field('existing_product_id').value);
        byId('bulk-product-details').hidden = !product;
        byId('bulk-current-cost').textContent = product ? product.cost : '—';
        byId('bulk-current-price').textContent = product ? product.price : '—';
        byId('bulk-stored-unit').textContent = product ? product.stored_unit : '—';
        if (!product) return;
        field('sale_unit').value = product.unit;
        field('product_name').value = product.name;
        price.value = product.price_value;
        priceManual = true;
        // Per-unit cost must never substitute for whole purchase cost.
    }

    pricingForm.addEventListener('input', event => {
        if (event.target.tagName === 'SELECT') return;
        if (event.target === price) priceManual = price.value.trim() !== '';
        if (event.target === quantity) quantityManual = quantity.value.trim() !== '';
        schedule();
    });
    pricingForm.addEventListener('change', event => {
        if (event.target.tagName !== 'SELECT') return;
        if (event.target === field('existing_product_id')) selectExistingProduct();
        schedule();
    });
    pricingForm.addEventListener('submit', event => {
        event.preventDefault();
        const requestSequence = invalidate();
        estimate(requestSequence);
    });
    pricingForm.querySelectorAll('[data-markup]').forEach(button => {
        button.addEventListener('click', () => {
            field('profit_mode').value = 'markup';
            field('markup_percent').value = button.dataset.markup;
            schedule();
        });
    });
    byId('bulk-reset-price').addEventListener('click', () => {
        priceManual = false;
        schedule();
    });
    if (applyForm) {
        const onApplyInput = event => {
            if (event.target === byId('bulk-new-cost')) costManual = true;
            updateApply();
        };
        applyForm.addEventListener('input', onApplyInput);
        applyForm.addEventListener('change', onApplyInput);
        applyForm.addEventListener('submit', event => {
            if (!ready || preview.disabled) event.preventDefault();
        });
    }
    byId('bulk-reset-price').hidden = false;
    byId('bulk-quick-prices').hidden = false;
    updateWeightMode();
    updateProfitMode();
    updateUnitLabels();
    updateApply();
    if (!ready && !error.textContent.trim()) status.textContent = text('bulk_waiting');
});
