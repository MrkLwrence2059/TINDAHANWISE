import json
import os
import sqlite3
import uuid
import re
import hmac
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP, localcontext
from zoneinfo import ZoneInfo

from flask import Flask, flash, redirect, render_template, request, session, url_for

from database import (
    DB_PATH,
    close_db_connections,
    current_time_string,
    format_money,
    generate_transaction_number,
    get_db_connection,
    get_stock_status,
    initialize_db,
    now_manila,
    parse_money_input,
    today_local_date_string,
)
from translations import TRANSLATIONS, t
from quantities import parse_id, parse_quantity, quantity_step, quantity_text, from_milli, unit_cost_from_milli
from ledger import restore_item
import store
from security import configure_security, safe_local_redirect

app = Flask(__name__)
app.config["DEMO_MODE"] = os.environ.get("VERCEL") == "1"
configure_security(app)
app.teardown_appcontext(close_db_connections)


def flash_t(key, category="success"):
    lang = session.get("lang", "en")
    flash(t(key, lang), category)


@app.before_request
def ensure_session_and_db():
    initialize_db()
    session.setdefault("lang", "en")
    session.setdefault("cart", {})
    if "sale_form_token" not in session:
        session["sale_form_token"] = uuid.uuid4().hex


@app.context_processor
def inject_globals():
    lang = session.get("lang", "en")
    return {
        "t": lambda key: t(key, lang),
        "current_lang": lang,
        "all_translations": json.dumps(TRANSLATIONS, ensure_ascii=False),
        "format_money": format_money,
        "currency_symbol": "₱",
        "get_stock_status": get_stock_status,
        "quantity_step": quantity_step,
        "quantity_text": quantity_text,
        "from_milli": from_milli,
        "unit_cost_from_milli": unit_cost_from_milli,
    }


@app.route("/set_language/<lang>")
def set_language(lang):
    if lang in {"en", "tl"}:
        session["lang"] = lang
    return redirect(safe_local_redirect(request.referrer, url_for("dashboard")))


@app.route("/")
def index():
    return redirect(url_for("dashboard"))


@app.route("/dashboard")
def dashboard():
    conn = get_db_connection()
    today = today_local_date_string()

    today_sales = conn.execute(
        "SELECT COALESCE(SUM(total_amount), 0) AS total FROM sales WHERE date(created_at) = ?",
        (today,),
    ).fetchone()["total"]
    today_profit = store.profit_total(conn, today, today)
    total_active_products = conn.execute(
        "SELECT COUNT(*) AS total FROM products WHERE is_active = 1"
    ).fetchone()["total"]
    low_stock_products = conn.execute(
        "SELECT COUNT(*) AS total FROM products WHERE is_active = 1 AND CAST(stock_quantity AS REAL) <= CAST(minimum_stock AS REAL)"
    ).fetchone()["total"]
    recent_sales = conn.execute(
        "SELECT s.id, s.transaction_number, s.total_amount, s.created_at FROM sales s ORDER BY s.created_at DESC LIMIT 8"
    ).fetchall()
    restock_products = conn.execute(
        "SELECT * FROM products WHERE is_active = 1 AND CAST(stock_quantity AS REAL) <= CAST(minimum_stock AS REAL) ORDER BY CAST(stock_quantity AS REAL) ASC LIMIT 8"
    ).fetchall()

    labels = []
    values = []
    now = now_manila()
    for offset in range(6, -1, -1):
        date_value = (now - timedelta(days=offset)).date().isoformat()
        total = conn.execute(
            "SELECT COALESCE(SUM(total_amount), 0) AS total FROM sales WHERE date(created_at) = ?",
            (date_value,),
        ).fetchone()["total"]
        labels.append(date_value[-2:])
        values.append(int(total))

    return render_template(
        "dashboard.html",
        today_sales=today_sales,
        today_profit=today_profit,
        total_active_products=total_active_products,
        low_stock_products=low_stock_products,
        recent_sales=recent_sales,
        restock_products=restock_products,
        chart_labels=labels,
        chart_values=values,
    )


@app.route("/products", methods=["GET", "POST"])
def products():
    conn = get_db_connection()

    if request.method == "POST":
        try:
            flash_t(store.save_product(conn, request.form))
        except ValueError as error:
            flash_t(str(error), 'error')
        except sqlite3.Error:
            conn.rollback()
            app.logger.exception('Failed to save product')
            flash_t('save_failed', 'error')
        return redirect(url_for("products"))

    search = request.args.get("search", "").strip()
    category = request.args.get("category", "")
    status_filter = request.args.get("status", "")
    archived_filter = request.args.get("archived", "0") == "1"

    query = ["1=1"]
    params = []
    if search:
        query.append("LOWER(name) LIKE ?")
        params.append(f"%{search.lower()}%")
    if category:
        query.append("category = ?")
        params.append(category)
    if status_filter == 'in_stock':
        query.append('CAST(stock_quantity AS REAL) > CAST(minimum_stock AS REAL)')
    elif status_filter == 'low_stock':
        query.append('CAST(stock_quantity AS REAL) > 0 AND CAST(stock_quantity AS REAL) <= CAST(minimum_stock AS REAL)')
    elif status_filter == 'out_of_stock':
        query.append('CAST(stock_quantity AS REAL) = 0')
    query.append("is_active = ?")
    params.append(0 if archived_filter else 1)

    rows = conn.execute(
        f"SELECT * FROM products WHERE {' AND '.join(query)} ORDER BY updated_at DESC",
        params,
    ).fetchall()
    categories = conn.execute(
        "SELECT DISTINCT category FROM products WHERE category IS NOT NULL AND category != '' ORDER BY category"
    ).fetchall()
    return render_template(
        "products.html",
        products=rows,
        categories=[row["category"] for row in categories],
        search=search,
        category=category,
        status_filter=status_filter,
        archived_filter=archived_filter,
        selected_category=category,
    )


@app.route("/products/<int:product_id>/delete", methods=["GET", "POST"])
def delete_product(product_id):
    if request.method == "POST" and request.form.get("confirm_delete") != "yes":
        flash_t("please_confirm", "error")
        return redirect(url_for("products"))

    conn = get_db_connection()
    try:
        if request.method == "POST":
            # Keep the history check and deletion in the same write transaction.
            conn.execute("BEGIN IMMEDIATE")
        product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if not product:
            flash_t("product_not_found", "error")
            return redirect(url_for("products"))
        has_sales = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM sale_items WHERE product_id = ?) "
            "OR EXISTS(SELECT 1 FROM stock_movements WHERE product_id = ? "
            "AND (reason = 'sale' OR reference_sale_id IS NOT NULL))",
            (product_id, product_id),
        ).fetchone()[0]
        if request.method == "GET":
            return render_template("delete_product.html", product=product, has_sales=has_sales)
        if has_sales:
            flash_t("product_delete_has_sales", "error")
            return redirect(url_for("products"))
        conn.execute("DELETE FROM stock_movements WHERE product_id = ?", (product_id,))
        conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
        conn.commit()
        cart = session.get("cart", {})
        cart.pop(str(product_id), None)
        session["cart"] = cart
        flash_t("product_deleted")
    except sqlite3.Error:
        conn.rollback()
        app.logger.exception("Failed to delete product")
        flash_t("product_delete_failed", "error")
    finally:
        conn.close()
    return redirect(url_for("products"))


@app.route("/inventory", methods=["GET", "POST"])
def inventory():
    conn = get_db_connection()

    if request.method == "POST":
        try:
            flash_t(store.change_inventory(conn, request.form))
        except ValueError as error:
            flash_t(str(error), 'error')
        except sqlite3.Error:
            conn.rollback()
            app.logger.exception('Failed to save inventory')
            flash_t('save_failed', 'error')
        return redirect(url_for("inventory"))

    search = request.args.get("search", "").strip()
    category = request.args.get("category", "")
    status_filter = request.args.get("status", "")
    query = ["is_active = 1"]
    params = []
    if search:
        query.append("LOWER(name) LIKE ?")
        params.append(f"%{search.lower()}%")
    if category:
        query.append("category = ?")
        params.append(category)
    if status_filter == 'in_stock':
        query.append('CAST(stock_quantity AS REAL) > CAST(minimum_stock AS REAL)')
    elif status_filter == 'low_stock':
        query.append('CAST(stock_quantity AS REAL) > 0 AND CAST(stock_quantity AS REAL) <= CAST(minimum_stock AS REAL)')
    elif status_filter == 'out_of_stock':
        query.append('CAST(stock_quantity AS REAL) = 0')

    products = conn.execute(f"SELECT * FROM products WHERE {' AND '.join(query)} ORDER BY updated_at DESC", params).fetchall()
    categories = conn.execute("SELECT DISTINCT category FROM products WHERE category IS NOT NULL AND category != '' ORDER BY category").fetchall()
    selected_ids = f"SELECT id FROM products WHERE {' AND '.join(query)}"
    batches = conn.execute(
        f'SELECT b.*, p.name AS product_name, p.unit AS product_unit, '
        '(SELECT COALESCE(SUM(a.quantity_milli), 0) FROM batch_allocations a '
        'WHERE a.batch_id = b.id AND a.sale_item_id IS NOT NULL) AS sold_milli FROM purchase_batches b '
        f'JOIN products p ON p.id = b.product_id WHERE p.id IN ({selected_ids}) '
        'ORDER BY b.purchased_on DESC, b.id DESC', params).fetchall()
    movements = conn.execute(
        f'SELECT m.*, p.name AS product_name, p.unit FROM stock_movements m '
        f'JOIN products p ON p.id = m.product_id WHERE p.id IN ({selected_ids}) '
        'ORDER BY m.created_at DESC, m.id DESC LIMIT 100', params).fetchall()
    corrections = conn.execute(
        f'SELECT c.*, p.name AS product_name, p.unit FROM batch_corrections c '
        f'JOIN purchase_batches b ON b.id = c.batch_id JOIN products p ON p.id = b.product_id '
        f'WHERE p.id IN ({selected_ids}) ORDER BY c.id DESC LIMIT 100', params).fetchall()
    return render_template(
        "inventory.html",
        batches=batches,
        movements=movements,
        corrections=corrections,
        category_filter=category,
        products=products,
        categories=[row["category"] for row in categories],
        search=search,
        category=category,
        status_filter=status_filter,
    )


@app.route("/benta", methods=["GET", "POST"])
def sales():
    conn = get_db_connection()
    cart = session.get('cart', {})
    if not isinstance(cart, dict):
        cart = {}
        session['cart'] = cart
        flash_t('sale_invalid', 'error')
    if request.method == 'POST':
        action = request.form.get('action')
        try:
            if action == 'clear_cart':
                cart = {}
            elif action == 'remove_item':
                cart.pop(str(parse_id(request.form.get('product_id'))), None)
            elif action in ('add_to_cart', 'update_cart'):
                product = store.product_by_id(conn, request.form.get('product_id'), active=True)
                key = str(product['id'])
                quantity = parse_quantity(request.form.get('quantity', ''), product['unit'], positive=action == 'add_to_cart')
                if action == 'add_to_cart':
                    quantity += parse_quantity(cart.get(key, {}).get('quantity', '0'), product['unit'])
                if quantity > product['stock_quantity']:
                    raise ValueError('not_enough_stock')
                if not quantity:
                    cart.pop(key, None)
                else:
                    if key not in cart and len(cart) >= 40:
                        raise ValueError('cart_capacity')
                    previous = cart.get(key)
                    cart[key] = store.cart_entry(product, quantity)
                    if previous:
                        cart[key]['quoted_price'] = previous.get('quoted_price', previous.get('product', {}).get('selling_price'))
                if action == 'add_to_cart':
                    flash_t('cart_item_added')
            elif action == 'review_prices':
                cart = {entry['key']: store.cart_entry(entry['product'], entry['quantity'])
                        for entry in store.cart_lines(conn, cart)}
                flash_t('cart_prices_reviewed')
            elif action == 'submit_sale':
                token = request.form.get('form_token', '')
                if not token or not hmac.compare_digest(token, session.get('sale_form_token', '')):
                    raise ValueError('sale_invalid')
                transaction_number, change = store.checkout(conn, cart, request.form.get('amount_received'), token)
                cart = {}
                session['sale_form_token'] = uuid.uuid4().hex
                flash(f"{t('sale_completed', session.get('lang', 'en'))} {transaction_number}. {t('change', session.get('lang', 'en'))}: {format_money(change)}", 'success')
            else:
                raise ValueError('invalid_action')
            session['cart'] = cart
        except ValueError as error:
            flash_t(str(error), 'error')
        except sqlite3.Error:
            conn.rollback()
            app.logger.exception('Failed to save sale')
            flash_t('sale_failed', 'error')
        return redirect(url_for('sales'))

    search = request.args.get('search', '').strip()
    products = conn.execute('SELECT * FROM products WHERE is_active = 1 ORDER BY name').fetchall()
    if search:
        products = [product for product in products if search.lower() in product['name'].lower()]
    cart_items = []
    for key, item in list(cart.items()):
        try:
            cart_items.extend(store.cart_lines(conn, {key: item}))
        except ValueError as error:
            cart.pop(key, None)
            session['cart'] = cart
            flash_t(str(error), 'error')
    return render_template('sales.html', products=products, cart_items=cart_items,
                           grand_total=sum(item['subtotal'] for item in cart_items),
                           prices_changed=any(item['price_changed'] for item in cart_items),
                           form_token=session.get('sale_form_token'), search=search)


@app.route("/sales/<int:sale_id>/delete", methods=["GET", "POST"])
def delete_sale(sale_id):
    if request.method == "POST" and request.form.get("confirm_delete") != "yes":
        flash_t("please_confirm", "error")
        return redirect(url_for("dashboard"))

    conn = get_db_connection()
    try:
        if request.method == "POST":
            conn.execute("BEGIN IMMEDIATE")
        sale = conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()
        if not sale:
            flash_t("sale_not_found", "error")
            return redirect(url_for("dashboard"))
        items = conn.execute(
            "SELECT * FROM sale_items WHERE sale_id = ? ORDER BY id", (sale_id,)
        ).fetchall()
        if request.method == "GET":
            return render_template("delete_sale.html", sale=sale, items=items)

        for item in items:
            restore_item(conn, item, current_time_string())
        # Remove the mistaken stock deduction, not unrelated restocks or adjustments.
        conn.execute(
            "DELETE FROM stock_movements WHERE reference_sale_id = ? AND reason = 'sale'", (sale_id,)
        )
        conn.execute(
            "UPDATE stock_movements SET reference_sale_id = NULL WHERE reference_sale_id = ?", (sale_id,)
        )
        number = re.fullmatch(r'SALE-(\d{8})-(\d+)', sale['transaction_number'], flags=re.ASCII)
        if number:
            conn.execute('INSERT INTO sale_number_sequences (sale_date,last_serial) VALUES (?,?) '
                         'ON CONFLICT(sale_date) DO UPDATE SET last_serial=MAX(last_serial,excluded.last_serial)',
                         (number[1], int(number[2])))
        conn.execute("DELETE FROM sales WHERE id = ?", (sale_id,))
        conn.commit()
        flash_t("sale_deleted")
    except (sqlite3.Error, ValueError):
        conn.rollback()
        app.logger.exception("Failed to delete sale")
        flash_t("sale_delete_failed", "error")
    finally:
        conn.close()
    return redirect(url_for("dashboard"))


PRICING_UNITS = ("kg", "bottle", "piece", "pack", "liter", "sachet", "other")


def pricing_number(text, error_key, money=False):
    text = str(text).strip()
    if money and text.startswith("₱"):
        text = text[1:].strip()
    pattern = r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?|\.\d+" if money else r"\d+(?:\.\d+)?|\.\d+"
    if len(text) > 80 or not re.fullmatch(pattern, text, flags=re.ASCII):
        raise ValueError(error_key)
    value = Decimal(text.replace(",", ""))
    if not value.is_finite() or not Decimal("0") <= value <= Decimal("1000000000"):
        raise ValueError(error_key)
    return value


def pricing_money(value):
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"₱ {abs(rounded) if rounded == 0 else rounded:,.2f}"


def pricing_quantity(text, unit, error_key, positive=False):
    value = pricing_number(text, error_key)
    step = Decimal("0.001") if unit in ("kg", "liter") else Decimal("1")
    if (positive and value <= 0) or value % step != 0:
        raise ValueError(error_key)
    return value


def pricing_estimate(data, lang):
    """Share Decimal-only arithmetic between the live preview and HTML fallback."""
    cost_display = None
    error_field = "total_purchase_cost"
    try:
        with localcontext() as context:
            context.prec = 180
            error_field = "sale_unit"
            unit = data.get("sale_unit", "piece")
            if unit not in PRICING_UNITS:
                raise ValueError("bulk_invalid_unit")
            error_field = "total_purchase_cost"
            purchase = pricing_number(data.get("total_purchase_cost", ""), "bulk_invalid_cost", money=True)
            error_field = "additional_expenses"
            expenses = pricing_number(data.get("additional_expenses", "0"), "bulk_invalid_expenses", money=True)
            total = purchase + expenses
            error_field = "weight_mode"
            weight_mode = data.get("weight_mode", "units")
            if weight_mode not in ("units", "estimated", "actual"):
                raise ValueError("bulk_invalid_weight_mode")
            custom = None
            loss = Decimal("0")
            if weight_mode == "units":
                error_field = "sellable_units"
                original = pricing_quantity(data.get("sellable_units", ""), unit, "bulk_invalid_units", positive=True)
            else:
                error_field = "sale_unit"
                if unit != "kg":
                    raise ValueError("bulk_weight_requires_kg")
                if weight_mode == "actual":
                    error_field = "actual_weight"
                    original = pricing_quantity(data.get("actual_weight", ""), unit, "bulk_invalid_actual_weight", positive=True)
                else:
                    error_field = "estimated_weight"
                    choice = data.get("estimated_weight", "25")
                    if choice not in ("25", "50", "custom"):
                        raise ValueError("bulk_invalid_estimated_weight")
                    error_field = "custom_weight"
                    custom_text = data.get("custom_weight", "").strip()
                    if custom_text or choice == "custom":
                        custom = pricing_quantity(custom_text, unit, "bulk_invalid_custom_weight", positive=True)
                    original = custom if choice == "custom" else Decimal(choice)
                error_field = "expected_loss"
                loss = pricing_quantity(data.get("expected_loss", "0"), unit, "bulk_invalid_loss")
                if loss >= original:
                    raise ValueError("bulk_invalid_loss")
            units = original - loss
            cost = total / units
            cost_display = pricing_money(cost)
            error_field = "expected_quantity"
            quantity = pricing_quantity(data.get("expected_quantity", "").strip() or str(units), unit, "bulk_invalid_quantity")
            error_field = "profit_mode"
            mode = data.get("profit_mode", "markup")
            if mode == "markup":
                error_field = "markup_percent"
                target = pricing_number(data.get("markup_percent", "15"), "bulk_invalid_profit")
            elif mode == "margin":
                error_field = "margin_percent"
                target = pricing_number(data.get("margin_percent", "25"), "bulk_invalid_margin")
                if target >= Decimal("100"):
                    raise ValueError("bulk_invalid_margin")
            elif mode == "fixed":
                error_field = "fixed_profit"
                target = pricing_number(data.get("fixed_profit", ""), "bulk_invalid_profit", money=True)
            else:
                raise ValueError("bulk_invalid_profit")

            def exact_price(unit_cost):
                if mode == "markup":
                    return unit_cost * (Decimal("1") + target / Decimal("100"))
                if mode == "margin":
                    return unit_cost / (Decimal("1") - target / Decimal("100"))
                return unit_cost + target

            exact = exact_price(cost)
            error_field = "rounding_step"
            step = pricing_number(data.get("rounding_step", "1"), "bulk_invalid_rounding")
            if step not in (Decimal("0.25"), Decimal("0.50"), Decimal("1")):
                raise ValueError("bulk_invalid_rounding")
            suggested = (exact / step).to_integral_value(rounding=ROUND_CEILING) * step
            error_field = "selling_price"
            manual_text = data.get("selling_price", "").strip()
            manual = pricing_number(manual_text, "bulk_invalid_price", money=True) if manual_text else suggested
            scenarios = []
            if weight_mode == "estimated":
                for label, weight in (("25", Decimal("25")), ("50", Decimal("50")), ("custom", custom)):
                    scenario = {"key": label, "weight": format(weight, "f") if weight is not None else None,
                                "provenance": "estimated", "error": None}
                    if weight is None:
                        scenario["error"] = t("bulk_custom_scenario_help", lang)
                    elif weight <= loss:
                        scenario["error"] = t("bulk_invalid_loss", lang)
                    else:
                        scenario_units = weight - loss
                        scenario_cost = total / scenario_units
                        scenario_exact = exact_price(scenario_cost)
                        scenario_price = (scenario_exact / step).to_integral_value(rounding=ROUND_CEILING) * step
                        scenario.update({
                            "sellable_quantity": format(scenario_units, "f"),
                            "cost_per_unit": pricing_money(scenario_cost),
                            "exact_price": pricing_money(scenario_exact),
                            "suggested_price": pricing_money(scenario_price),
                        })
                    scenarios.append(scenario)

            def metrics(price):
                per_unit = price - cost
                revenue = price * quantity
                cogs = cost * quantity
                profit = revenue - cogs
                status = "loss" if per_unit < 0 else "break_even" if per_unit == 0 else "profit"
                loss = max(-per_unit, Decimal("0"))
                total_loss = max(-profit, Decimal("0"))
                warning = ""
                if status == "loss":
                    warning = t("bulk_loss_message", lang).format(
                        unit=t("pricing_unit_" + unit, lang), loss=pricing_money(loss), total=pricing_money(total_loss)
                    )
                elif status == "break_even":
                    warning = t("bulk_break_even_message", lang)
                margin = "—" if price == 0 else f'{(per_unit / price * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP):.1f}%'
                return {
                    "price": pricing_money(price), "profit_per_unit": pricing_money(per_unit),
                    "margin": margin, "revenue": pricing_money(revenue), "cogs": pricing_money(cogs),
                    "profit": pricing_money(profit), "loss_per_unit": pricing_money(loss),
                    "total_loss": pricing_money(total_loss), "status": status, "warning": warning,
                }

            result = {
                "cost_per_unit": cost_display, "cost_value": str(cost), "sale_unit": unit,
                "exact_price": pricing_money(exact), "suggested_price": pricing_money(suggested),
                "suggested_value": format(suggested, ".2f"), "break_even_price": cost_display,
                "my_price_value": format(manual, "f"), "expected_quantity": format(quantity, "f"),
                "suggested": metrics(suggested), "manual": metrics(manual),
                "weight_mode": weight_mode, "original_quantity": format(original, "f"),
                "sellable_quantity": format(units, "f"), "expected_loss": format(loss, "f"),
                "total_batch_cost": pricing_money(total), "additional_expenses": pricing_money(expenses),
                "scenarios": scenarios,
            }
            return {"result": result, "cost_per_unit": cost_display, "error": None, "field_errors": {}}
    except (ValueError, InvalidOperation) as error:
        key = str(error) if isinstance(error, ValueError) else "bulk_invalid_price"
        message = t(key, lang)
        return {"result": None, "cost_per_unit": cost_display, "error": message,
                "field_errors": {error_field: message}}


def pricing_product_options(products):
    aliases = {
        "kilogram": "kg", "kilograms": "kg", "kilo": "kg", "litre": "liter", "liters": "liter",
        "litres": "liter", "l": "liter", "pieces": "piece", "pc": "piece", "pcs": "piece",
        "bottles": "bottle", "packs": "pack", "sachets": "sachet",
    }
    options = []
    for product in products:
        raw_unit = product["unit"].strip().lower()
        unit = aliases.get(raw_unit, raw_unit)
        cost = Decimal(product["cost_price"]) / Decimal("100")
        price = Decimal(product["selling_price"]) / Decimal("100")
        options.append({
            "id": str(product["id"]), "name": product["name"], "stored_unit": product["unit"],
            "unit": unit if unit in PRICING_UNITS else "other", "cost_value": str(cost), "price_value": str(price),
            "cost": pricing_money(cost), "price": pricing_money(price),
        })
    return options


@app.route("/pricing-simulator/estimate", methods=["POST"])
def pricing_live_estimate():
    payload = pricing_estimate(request.form, session.get("lang", "en"))
    return payload, 422 if payload["error"] else 200, {"Cache-Control": "no-store"}


@app.route("/pricing-simulator", methods=["GET", "POST"])
def pricing_simulator():
    lang = session.get("lang", "en")
    payload = {"result": None, "cost_per_unit": None, "error": None}
    confirmation = None
    conn = get_db_connection()
    try:
        if request.method == "GET":
            session.pop("pricing_confirmation", None)
        elif request.form.get("action") == "simulate":
            payload = pricing_estimate(request.form, lang)
        elif request.form.get("action") == "preview_price":
            session.pop("pricing_confirmation", None)
            try:
                product_id = request.form.get("product_id", "")
                if not re.fullmatch(r"[0-9]{1,18}", product_id):
                    raise ValueError("bulk_invalid_product")
                product = conn.execute("SELECT * FROM products WHERE id = ? AND is_active = 1", (int(product_id),)).fetchone()
                if not product:
                    raise ValueError("bulk_invalid_product")
                with localcontext() as context:
                    context.prec = 90
                    new_price = pricing_number(request.form.get("new_price", ""), "bulk_invalid_price", money=True)
                    new_price = new_price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    update_cost = request.form.get("update_cost") == "on"
                    new_cost = None
                    if update_cost:
                        new_cost = pricing_number(request.form.get("new_cost_price", ""), "bulk_invalid_cost", money=True)
                        new_cost = new_cost.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                pending = {
                    "product_id": product["id"], "name": product["name"], "token": uuid.uuid4().hex,
                    "old_price": product["selling_price"], "old_cost": product["cost_price"],
                    "new_price": str(new_price), "new_cost": str(new_cost) if new_cost is not None else None,
                }
                session["pricing_confirmation"] = pending
                old_price = format_money(product["selling_price"])
                confirmation = {
                    "product_id": product["id"], "name": product["name"], "old_price": old_price,
                    "new_price": pricing_money(new_price), "new_price_value": str(new_price),
                    "new_cost_value": str(new_cost) if new_cost is not None else "", "update_cost": update_cost,
                    "message": t("bulk_confirm_message", lang).format(product=product["name"], old=old_price, new=pricing_money(new_price)),
                    "cost_message": t("bulk_confirm_cost", lang).format(cost=pricing_money(new_cost)) if update_cost else "",
                    "token": pending["token"],
                }
            except (ValueError, InvalidOperation) as error:
                payload["error"] = t(str(error) if isinstance(error, ValueError) else "bulk_invalid_price", lang)
        elif request.form.get("action") == "apply_price":
            pending = session.get("pricing_confirmation")
            token = request.form.get("confirmation_token", "")
            if not pending or request.form.get("confirm_apply") != "on" or not hmac.compare_digest(token.encode(), pending["token"].encode()):
                payload["error"] = t("bulk_invalid_confirmation", lang)
            else:
                # Save only the reviewed values, never replacement amounts from the confirmation POST.
                new_price = int(Decimal(pending["new_price"]) * Decimal("100"))
                new_cost = (
                    int(Decimal(pending["new_cost"]) * Decimal("100"))
                    if pending["new_cost"] is not None and request.form.get("update_cost") == "on" else None
                )
                updated = conn.execute(
                    "UPDATE products SET selling_price = ?, cost_price = COALESCE(?, cost_price), updated_at = ? "
                    "WHERE id = ? AND is_active = 1 AND selling_price = ? AND cost_price = ? AND name = ?",
                    (new_price, new_cost, current_time_string(), pending["product_id"], pending["old_price"], pending["old_cost"], pending["name"]),
                )
                conn.commit()
                session.pop("pricing_confirmation", None)
                if updated.rowcount == 1:
                    flash_t("bulk_saved")
                    return redirect(url_for("pricing_simulator"))
                payload["error"] = t("bulk_price_changed", lang)
        products = conn.execute("SELECT * FROM products WHERE is_active = 1 ORDER BY name").fetchall()
        return render_template(
            "pricing_simulator.html", products=products, product_options=pricing_product_options(products),
            result=payload["result"], live_cost=payload["cost_per_unit"], pricing_error=payload["error"],
            confirmation=confirmation, pricing_money=pricing_money, field_errors=payload.get("field_errors", {}),
        )
    finally:
        conn.close()


@app.route("/analytics")
def analytics():
    conn = get_db_connection()
    choice = request.args.get("range", "7d")
    end = now_manila()
    if choice == "today":
        start = end.replace(hour=0, minute=0, second=0, microsecond=0)
    elif choice == "month":
        start = end.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        start = end - timedelta(days=6)
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)

    start_str = start.strftime("%Y-%m-%d %H:%M:%S")
    end_str = end.strftime("%Y-%m-%d %H:%M:%S")

    total_sales = conn.execute(
        "SELECT COALESCE(SUM(total_amount), 0) AS total FROM sales WHERE created_at >= ? AND created_at <= ?",
        (start_str, end_str),
    ).fetchone()["total"]
    estimated_profit = store.profit_total(conn, start_str, end_str)
    transaction_count = conn.execute(
        "SELECT COUNT(*) AS total FROM sales WHERE created_at >= ? AND created_at <= ?",
        (start_str, end_str),
    ).fetchone()["total"]
    quantities = {}
    for item in conn.execute('SELECT product_name_snapshot, quantity FROM sale_items si JOIN sales s ON s.id=si.sale_id WHERE s.created_at>=? AND s.created_at<=?', (start_str, end_str)):
        name = item['product_name_snapshot']
        quantities[name] = quantities.get(name, Decimal(0)) + item['quantity']
    best_sellers = [{'name': name, 'qty': qty} for name, qty in sorted(quantities.items(), key=lambda item: item[1], reverse=True)[:10]]
    trend_rows = conn.execute(
        "SELECT date(created_at) AS day, COALESCE(SUM(total_amount), 0) AS total FROM sales WHERE created_at >= ? AND created_at <= ? GROUP BY date(created_at) ORDER BY day",
        (start_str, end_str),
    ).fetchall()
    low_stock = conn.execute(
        "SELECT * FROM products WHERE is_active = 1 AND CAST(stock_quantity AS REAL) <= CAST(minimum_stock AS REAL) ORDER BY CAST(stock_quantity AS REAL) ASC LIMIT 10"
    ).fetchall()

    return render_template(
        "analytics.html",
        range_choice=choice,
        total_sales=total_sales,
        estimated_profit=estimated_profit,
        transaction_count=transaction_count,
        best_sellers=best_sellers,
        trend_rows=trend_rows,
        low_stock=low_stock,
        start_date=start.strftime("%Y-%m-%d"),
        end_date=end.strftime("%Y-%m-%d"),
    )


if __name__ == "__main__":
    app.run(debug=False, host="127.0.0.1", port=5000)
