from app.admin_bike_delivery_transforms import (
    normalize_bike_pricing,
    normalize_bike_rider,
    normalize_bike_riders_list,
)
from app.admin_bike_delivery_defaults import (
    EMPTY_BIKE_DELIVERY_PRICING,
    EMPTY_BIKE_DELIVERY_RIDERS,
    EMPTY_BIKE_DELIVERY_STATS,
    EMPTY_BIKE_DELIVERY_ZONES,
)
from datetime import datetime, timedelta, timezone
from functools import wraps
import secrets
import hmac

from flask import Blueprint, current_app, flash, get_flashed_messages, jsonify, redirect, render_template, request, session, url_for

from app.services.api_client import (
    ApiError,
    admin_login,
    get_owner_overview,
    get_owner_call_system,
    set_owner_call_system,
    approve_admin_landmark_payment,
    create_admin_landmark_km_bundle_pack,
    delete_admin_landmark_km_bundle_pack,
    get_admin_landmark_fixed_route_plans,
    get_admin_landmark_km_bundle_packs,
    get_admin_landmark_km_bundle_subscriptions,
    get_admin_landmark_pending_payments,
    reject_admin_landmark_payment,
    update_admin_landmark_km_bundle_pack,
    get_admin_live_trips,
    get_admin_revenue,
    get_admin_ride_tiers,
    get_admin_stats,
    get_admin_users,
    get_admin_user,
    invite_admin_user,
    delete_admin_user,
    update_admin_user_status,
    get_admin_drivers,
    get_admin_driver,
    get_admin_driver_stats,
    update_admin_driver_status,
    unlock_admin_driver,
    get_admin_service_fees,
    delete_admin_driver,
    get_admin_bike_delivery_stats,
    get_admin_bike_delivery_pricing,
    get_admin_bike_delivery_zones,
    get_admin_bike_delivery_riders,
    get_admin_bike_delivery_rider,
    onboard_admin_bike_rider,
    update_admin_bike_rider_status,
    get_admin_trips_map,
    get_admin_trips,
    get_admin_payment_stats,
    get_admin_payment_transactions,
    settle_admin_payments,
    get_admin_wallet_stats,
    get_admin_wallet_holders,
    get_admin_analytics_daily_rides,
    get_admin_analytics_success_rate,
    get_admin_analytics_growth,
    get_admin_analytics_heatmap,
    get_admin_analytics_cities,
    get_admin_support_tickets,
    get_admin_support_sla,
    get_admin_support_agents,
    update_admin_support_ticket,
    get_admin_ops_notifications,
    mark_admin_ops_notifications_read,
    send_admin_announcement,
    list_admin_announcements,
    update_admin_announcement,
    delete_admin_announcement,
    get_admin_ops_notification_settings,
    update_admin_ops_notification_settings,
    get_admin_platform_settings,
    update_admin_platform_settings,
    get_admin_bike_delivery_settings,
    update_admin_bike_delivery_settings,
    get_admin_dispatch_config,
    update_admin_dispatch_config,
    get_admin_dispatch_monitor,
    get_admin_dispatch_analytics,
    restrict_admin_dispatch_driver,
    reassign_admin_dispatch,
    get_admin_landing_page,
    update_admin_landing_page,
    get_admin_funding_requests,
    delete_admin_funding_request,
    approve_admin_funding_request,
    reject_admin_funding_request,
    get_admin_withdrawals,
    approve_admin_withdrawal,
    mark_admin_withdrawal_paid,
    reject_admin_withdrawal,
    get_admin_sos_alerts,
    acknowledge_admin_sos,
    resolve_admin_sos,
    get_admin_accident_reports,
    acknowledge_admin_accident,
    resolve_admin_accident,
    get_admin_report_trips,
    get_admin_report_drivers,
    get_admin_report_users,
)
from app.services.landing_content import invalidate_landing_cache, merge_landing_page
from app.services.landmark_transforms import (
    fixed_route_plan_to_ui,
    km_bundle_pack_to_ui,
    km_bundle_subscription_to_ui,
)
from app.admin_api_transforms import (
    live_trips_to_map,
    normalize_admin_trips_list,
    normalize_dashboard_stats,
    normalize_daily_rides,
    normalize_city_performance,
    normalize_growth,
    normalize_heatmap,
    normalize_revenue,
    normalize_ride_tiers,
    normalize_success_rate,
)
from app.admin_ops_transforms import (
    normalize_accident_list,
    normalize_funding_list,
    account_display_name,
    normalize_report_list,
    normalize_sos_list,
    normalize_withdrawal_list,
)
from app.admin_defaults import build_empty_admin_stats
from app.services.navigation_guard import (
    grant_admin_entry,
    has_admin_entry,
    revoke_admin_entry,
)

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")

EMPTY_STATS = build_empty_admin_stats()


def admin_entry_required(view):
    @wraps(view)
    def wrapped(**kwargs):
        if not has_admin_entry():
            return redirect(url_for("main.home"))
        return view(**kwargs)

    return wrapped


def _normalize_live_trips_payload(raw):
    if isinstance(raw, list):
        return live_trips_to_map(raw)
    if isinstance(raw, dict):
        markers = raw.get("markers") or []
        if markers:
            return raw
    return live_trips_to_map([])


def _load_dashboard_stats(token):
    try:
        return normalize_dashboard_stats(get_admin_stats(token))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            raise
        return EMPTY_STATS


def _load_live_trips_map(token):
    try:
        return _normalize_live_trips_payload(get_admin_live_trips(token))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            raise
        return live_trips_to_map([])


def _load_revenue_chart(token, period="1Y"):
    try:
        return normalize_revenue(get_admin_revenue(token, period), period)
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            raise
        return normalize_revenue([], period)


def _payment_stat_card(amount_ngn, transaction_count, provider_label=None):
    card = {
        "amount_ngn": round(float(amount_ngn or 0), 2),
        "transaction_count": int(transaction_count or 0),
    }
    if provider_label:
        card["provider_label"] = provider_label
    return card


def _parse_tx_datetime(value):
    if not value:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _payment_stats_fallback(token):
    """Build 24h KPIs from transactions when the dedicated stats API is unavailable."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    page = 1
    limit = 200
    rows = []
    while page <= 10:
        data = get_admin_payment_transactions(token, page=page, limit=limit)
        batch = data.get("transactions") or []
        rows.extend(batch)
        if page >= int(data.get("total_pages") or 1):
            break
        page += 1

    recent = []
    for tx in rows:
        created = _parse_tx_datetime(tx.get("created_at"))
        if created and created >= cutoff:
            recent.append(tx)

    successful = [tx for tx in recent if tx.get("status") == "success"]
    failed = [tx for tx in recent if tx.get("status") == "failed"]
    funding = [tx for tx in successful if tx.get("type_label") == "Wallet funding"]
    refunds = [tx for tx in successful if tx.get("type_label") == "Refund"]

    return {
        "successful_24h": _payment_stat_card(
            sum(float(tx.get("amount_ngn") or 0) for tx in successful),
            len(successful),
        ),
        "failed_24h": _payment_stat_card(
            sum(float(tx.get("amount_ngn") or 0) for tx in failed),
            len(failed),
        ),
        "wallet_funding_24h": _payment_stat_card(
            sum(float(tx.get("amount_ngn") or 0) for tx in funding),
            len(funding),
            "paystack",
        ),
        "refunds_24h": _payment_stat_card(
            sum(float(tx.get("amount_ngn") or 0) for tx in refunds),
            len(refunds),
        ),
    }


def _wallet_stats_fallback(token):
    """Build wallet KPIs when /wallet/stats is unavailable on the API."""
    holders_data = get_admin_wallet_holders(token, page=1, limit=500, sort="balance")
    total_funds = sum(float(item.get("balance_ngn") or 0) for item in holders_data.get("items") or [])
    try:
        payment_stats = get_admin_payment_stats(token)
    except ApiError as exc:
        if exc.status_code != 404:
            raise
        payment_stats = _payment_stats_fallback(token)

    funding = payment_stats.get("wallet_funding_24h") or {}
    refunds = payment_stats.get("refunds_24h") or {}
    successful = payment_stats.get("successful_24h") or {}

    inflow_count = int(funding.get("transaction_count") or 0)
    refund_count = int(refunds.get("transaction_count") or 0)
    outflow_amount = max(
        float(successful.get("amount_ngn") or 0) - float(funding.get("amount_ngn") or 0),
        0,
    )

    return {
        "total_wallet_funds": round(total_funds, 2),
        "inflow_24h": {
            "amount_ngn": float(funding.get("amount_ngn") or 0),
            "transaction_count": inflow_count,
            "trend_label": f"{inflow_count:,} fundings",
        },
        "outflow_24h": {
            "amount_ngn": outflow_amount,
            "transaction_count": None,
            "trend_label": "Trips + payouts",
        },
        "auto_refunds_24h": {
            "amount_ngn": float(refunds.get("amount_ngn") or 0),
            "transaction_count": refund_count,
            "trend_label": "Per-km reconciliation",
        },
    }


def _wants_json_response():
    if request.path.startswith("/admin/api/"):
        return True
    best = request.accept_mimetypes.best_match(["application/json", "text/html"])
    return best == "application/json"


def admin_required(view):
    @wraps(view)
    def wrapped(**kwargs):
        if not has_admin_entry():
            if _wants_json_response():
                return jsonify({"message": "Admin portal access required."}), 401
            return redirect(url_for("main.home"))
        if not session.get("admin_token"):
            if _wants_json_response():
                return jsonify({"message": "Please sign in to the admin portal."}), 401
            flash("Please sign in to the admin portal.", "error")
            return redirect(url_for("admin.login_page"))
        return view(**kwargs)

    return wrapped


def _admin_token():
    return session.get("admin_token")


def _handle_api_error(exc: ApiError):
    """Only auth failures should interrupt the admin session."""
    if exc.status_code in {401, 403}:
        session.pop("admin_token", None)
        session.pop("admin_email", None)
        flash("Session expired. Please sign in again.", "error")
        return redirect(url_for("admin.login_page"))
    return None


def _login_flash_messages():
    """Keep a single, most-recent banner on the login page."""
    messages = get_flashed_messages(with_categories=True)
    if not messages:
        return
    category, message = messages[-1]
    flash(message, category)


@admin_bp.route("/enter", methods=["POST"])
def enter_portal():
    grant_admin_entry()
    if session.get("owner_token"):
        return redirect(url_for("admin.owner_dashboard"))
    if session.get("admin_token"):
        return redirect(url_for("admin.dashboard"))
    return redirect(url_for("admin.login_page"))


@admin_bp.route("/login", methods=["GET", "POST"])
@admin_entry_required
def login_page():
    if session.get("owner_token"):
        return redirect(url_for("admin.owner_dashboard"))
    if session.get("admin_token"):
        return redirect(url_for("admin.dashboard"))

    email = ""
    if request.method == "GET":
        _login_flash_messages()

    if request.method == "POST":
        get_flashed_messages()
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")

        try:
            result = admin_login(email, password)
            if result.get("role") == "owner" or (result.get("user") or {}).get("role") == "owner":
                session.pop("admin_token", None)
                session.pop("admin_email", None)
                session["owner_token"] = result["access_token"]
                session["owner_email"] = email
                session["owner_csrf"] = secrets.token_urlsafe(32)
                grant_admin_entry()
                return redirect(url_for("admin.owner_dashboard"))
            session.pop("owner_token", None)
            session.pop("owner_email", None)
            session.pop("owner_csrf", None)
            session["admin_token"] = result.get("access_token")
            session["admin_email"] = email
            grant_admin_entry()
            flash("Signed in successfully.", "success")
            return redirect(url_for("admin.dashboard"))
        except ApiError as exc:
            flash(exc.message, "error")

    return render_template("admin/login.html", email=email)


@admin_bp.route("/")
@admin_required
def dashboard():
    token = _admin_token()
    try:
        stats = _load_dashboard_stats(token)
        live_trips = _load_live_trips_map(token)
        revenue_chart = _load_revenue_chart(token, "1Y")
    except ApiError as exc:
        redirect_response = _handle_api_error(exc)
        if redirect_response:
            return redirect_response
        stats = EMPTY_STATS
        live_trips = live_trips_to_map([])
        revenue_chart = normalize_revenue([], "1Y")

    return render_template(
        "admin/dashboard.html",
        active_page="dashboard",
        stats=stats,
        live_trips=live_trips,
        revenue_chart=revenue_chart,
    )


@admin_bp.route("/users")
@admin_required
def users():
    return render_template("admin/users.html", active_page="users")


@admin_bp.route("/drivers")
@admin_required
def drivers():
    return render_template("admin/drivers.html", active_page="drivers")


@admin_bp.route("/tricycle")
@admin_required
def tricycle():
    return render_template("admin/tricycle.html", active_page="tricycle")


@admin_bp.route("/bike-delivery")
@admin_required
def bike_delivery():
    return render_template("admin/bike_delivery.html", active_page="bike_delivery")


@admin_bp.route("/trips")
@admin_required
def trips():
    return render_template("admin/trips.html", active_page="trips")


@admin_bp.route("/payments")
@admin_required
def payments():
    return render_template("admin/payments.html", active_page="payments")


@admin_bp.route("/service-fees")
@admin_required
def service_fees():
    return render_template("admin/service_fees.html", active_page="service_fees")


@admin_bp.route("/api/service-fees")
@admin_required
def api_service_fees():
    try:
        return jsonify(get_admin_service_fees(_admin_token(), status=request.args.get("status")))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/wallets")
@admin_required
def wallets():
    return render_template("admin/wallets.html", active_page="wallets")


@admin_bp.route("/support")
@admin_required
def support():
    return render_template("admin/support.html", active_page="support")


@admin_bp.route("/announcements")
@admin_required
def announcements():
    return render_template("admin/announcements.html", active_page="announcements")


@admin_bp.route("/api/announcements", methods=["POST"])
@admin_required
def api_announcements():
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(send_admin_announcement(_admin_token(), payload))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code
    except Exception:
        current_app.logger.exception("Admin announcement send failed")
        return jsonify({"message": "Announcements are temporarily unavailable. Please try again."}), 502


@admin_bp.route("/api/announcements", methods=["GET"])
@admin_required
def api_announcements_list():
    try:
        return jsonify(list_admin_announcements(
            _admin_token(),
            page=request.args.get("page", 1, type=int),
            limit=request.args.get("limit", 50, type=int),
        ))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code
    except Exception:
        current_app.logger.exception("Admin announcements could not be loaded")
        return jsonify({"message": "Announcements are temporarily unavailable. Please try again."}), 502


@admin_bp.route("/api/announcements/<announcement_id>", methods=["PATCH"])
@admin_required
def api_announcement_update(announcement_id):
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(update_admin_announcement(_admin_token(), announcement_id, payload))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code
    except Exception:
        current_app.logger.exception("Admin announcement update failed")
        return jsonify({"message": "Announcements are temporarily unavailable. Please try again."}), 502


@admin_bp.route("/api/announcements/<announcement_id>", methods=["DELETE"])
@admin_required
def api_announcement_delete(announcement_id):
    try:
        return jsonify(delete_admin_announcement(_admin_token(), announcement_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code
    except Exception:
        current_app.logger.exception("Admin announcement delete failed")
        return jsonify({"message": "Announcements are temporarily unavailable. Please try again."}), 502


@admin_bp.route("/notifications")
@admin_required
def notifications():
    return render_template("admin/notifications.html", active_page="notifications")


@admin_bp.route("/sos")
@admin_required
def sos_page():
    return render_template("admin/sos.html", active_page="sos")


@admin_bp.route("/accidents")
@admin_required
def accidents_page():
    return render_template("admin/accidents.html", active_page="accidents")


@admin_bp.route("/reports")
@admin_required
def reports_page():
    return render_template("admin/reports.html", active_page="reports")


@admin_bp.route("/analytics")
@admin_required
def analytics():
    return render_template("admin/analytics.html", active_page="analytics")


@admin_bp.route("/settings")
@admin_required
def settings_page():
    return render_template("admin/settings.html", active_page="settings")


# ---------------------------------------------------------------------------
# Landmark booking: Fixed Routes, KM Packs, Subscriptions, Transactions.
# ---------------------------------------------------------------------------

def _landmark_subscribers(rows, token):
    """Resolve names and emails once per unique subscriber; never use a pack/bank name."""
    from concurrent.futures import ThreadPoolExecutor, wait
    from app.services.landmark_transforms import account_email, subscriber_identity
    for row in rows:
        row.update(subscriber_identity(row))
    missing = {
        str(row["subscriber_id"])
        for row in rows
        if row.get("subscriber_id") and (not row.get("subscriber_name") or not row.get("subscriber_email"))
    }

    def lookup(user_id):
        try:
            account = get_admin_user(token, user_id, timeout=(2, 4), max_attempts=1)
            return user_id, {
                "name": account_display_name(account),
                "email": account_email(account),
            }
        except ApiError:
            return user_id, {"name": "", "email": ""}

    found = {}
    if missing:
        executor = ThreadPoolExecutor(max_workers=4)
        futures = [executor.submit(lookup, user_id) for user_id in missing]
        try:
            completed, _ = wait(futures, timeout=6)
            found = dict(future.result() for future in completed)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
    for row in rows:
        info = found.get(str(row.get("subscriber_id"))) or {}
        row["subscriber_name"] = row.get("subscriber_name") or info.get("name") or "Name unavailable"
        row["subscriber_email"] = row.get("subscriber_email") or info.get("email") or ""
    return rows


def _payment_user_ids(payments, token):
    """Pending payments from older API builds omit user_id; the plan rows still have it."""
    if not payments or all(row.get("user_id") or row.get("subscriber_id") for row in payments):
        return
    plan_users = {}
    try:
        for plan in get_admin_landmark_fixed_route_plans(token) or []:
            if isinstance(plan, dict) and plan.get("id") and plan.get("user_id"):
                plan_users[str(plan["id"])] = plan["user_id"]
    except ApiError:
        pass
    try:
        for plan in get_admin_landmark_km_bundle_subscriptions(token) or []:
            if isinstance(plan, dict) and plan.get("id") and plan.get("user_id"):
                plan_users[str(plan["id"])] = plan["user_id"]
    except ApiError:
        pass
    for payment in payments:
        if payment.get("user_id") or payment.get("subscriber_id"):
            continue
        payment["user_id"] = plan_users.get(str(payment.get("plan_id") or ""))


@admin_bp.route("/landmark/fixed-routes", methods=["GET", "POST"])
@admin_required
def landmark_fixed_routes():
    token = _admin_token()
    if request.method == "POST":
        try:
            eligible = request.form.getlist("eligible_vehicles")
            payload = {
                "fixed_route_enabled": request.form.get("fixed_route_enabled") == "1",
                "fixed_route_weekly_enabled": request.form.get("fixed_route_weekly_enabled") == "1",
                "fixed_route_monthly_enabled": request.form.get("fixed_route_monthly_enabled") == "1",
                "fixed_route_discount_percent": request.form.get("fixed_route_discount_percent", type=float) or 0,
                "fixed_route_eligible_vehicles": eligible or ["keke", "economy", "comfort", "premium"],
            }
            update_admin_platform_settings(token, payload)
            flash("Fixed Route settings updated.", "success")
        except ApiError as exc:
            flash(exc.message, "error")
        return redirect(url_for("admin.landmark_fixed_routes"))

    try:
        settings_data = get_admin_platform_settings(token)
    except ApiError as exc:
        flash(exc.message, "error")
        settings_data = {}

    plans = []
    try:
        rows = get_admin_landmark_fixed_route_plans(token)
        plans = _landmark_subscribers([fixed_route_plan_to_ui(p) for p in (rows or [])], token)
    except ApiError as exc:
        flash(exc.message, "error")

    return render_template(
        "admin/landmark_fixed_routes.html",
        active_page="landmark_fixed_routes",
        settings=settings_data,
        plans=plans,
        vehicle_choices=["keke", "economy", "comfort", "premium"],
    )


@admin_bp.route("/landmark/km-packs", methods=["GET", "POST"])
@admin_required
def landmark_km_packs():
    token = _admin_token()
    if request.method == "POST":
        action = request.form.get("action", "create")
        try:
            if action == "create":
                create_admin_landmark_km_bundle_pack(
                    token,
                    {
                        "name": request.form.get("name") or None,
                        "km_amount": request.form.get("km_amount", type=float),
                        "price_ngn": request.form.get("price_ngn", type=float),
                        "discount_percent": request.form.get("discount_percent", type=float) or 0,
                        "is_active": True,
                    },
                )
                flash("KM Pack created.", "success")
            elif action == "toggle":
                pack_id = request.form.get("pack_id")
                is_active = request.form.get("is_active") == "1"
                update_admin_landmark_km_bundle_pack(token, pack_id, {"is_active": not is_active})
                flash("KM Pack updated.", "success")
            elif action == "delete":
                pack_id = request.form.get("pack_id")
                delete_admin_landmark_km_bundle_pack(token, pack_id)
                flash("KM Pack removed.", "success")
        except ApiError as exc:
            flash(exc.message, "error")
        return redirect(url_for("admin.landmark_km_packs"))

    packs = []
    try:
        rows = get_admin_landmark_km_bundle_packs(token)
        packs = [km_bundle_pack_to_ui(p) for p in (rows or [])]
    except ApiError as exc:
        flash(exc.message, "error")

    try:
        settings_data = get_admin_platform_settings(token)
    except ApiError:
        settings_data = {}

    subscriptions = []
    try:
        subscriptions = _landmark_subscribers([
            km_bundle_subscription_to_ui(row)
            for row in (get_admin_landmark_km_bundle_subscriptions(token) or [])
        ], token)
    except ApiError as exc:
        flash(exc.message, "error")
    return render_template(
        "admin/landmark_km_packs.html",
        subscriptions=subscriptions,
        active_page="landmark_km_packs",
        packs=packs,
        settings=settings_data,
    )


@admin_bp.route("/landmark/km-packs/rate", methods=["POST"])
@admin_required
def landmark_km_packs_rate():
    token = _admin_token()
    try:
        rate = request.form.get("landmark_km_bundle_per_km_rate_ngn", type=float)
        update_admin_platform_settings(token, {"landmark_km_bundle_per_km_rate_ngn": rate})
        flash("KM Pack driver-payout rate updated.", "success")
    except ApiError as exc:
        flash(exc.message, "error")
    return redirect(url_for("admin.landmark_km_packs"))


@admin_bp.route("/landmark/subscriptions")
@admin_required
def landmark_subscriptions():
    token = _admin_token()
    rows = []
    try:
        fixed_rows = get_admin_landmark_fixed_route_plans(token)
        for row in fixed_rows or []:
            ui = fixed_route_plan_to_ui(row)
            ui["kind"] = "Fixed Route"
            ui["plan_summary"] = f"{row.get('pickup_address', '')} ↔ {row.get('destination_address', '')}"
            rows.append(ui)
    except ApiError as exc:
        flash(exc.message, "error")
    try:
        km_rows = get_admin_landmark_km_bundle_subscriptions(token)
        for row in km_rows or []:
            ui = km_bundle_subscription_to_ui(row)
            ui["kind"] = "KM Pack"
            ui["plan_summary"] = f"{row.get('km_total', 0):g} KM"
            rows.append(ui)
    except ApiError as exc:
        flash(exc.message, "error")

    _landmark_subscribers(rows, token)
    order = {"active": 0, "paused": 1, "pending_payment": 2, "expired": 3, "exhausted": 3, "cancelled": 4}
    rows.sort(key=lambda item: order.get(item["status"], 5))

    return render_template(
        "admin/landmark_subscriptions.html",
        active_page="landmark_subscriptions",
        rows=rows,
    )


@admin_bp.route("/landmark/transactions", methods=["GET"])
@admin_required
def landmark_transactions():
    token = _admin_token()
    payments = []
    try:
        from app.services.landmark_transforms import format_datetime
        response = get_admin_landmark_pending_payments(token)
        # API versions have returned both a bare list and an envelope.
        if isinstance(response, dict):
            payments = response.get("payments") or response.get("items") or response.get("data") or []
        elif isinstance(response, list):
            payments = response
        else:
            payments = []
        payments = [payment for payment in payments if isinstance(payment, dict)]
        _payment_user_ids(payments, token)
        payments = _landmark_subscribers(payments, token)
        for payment in payments:
            payment["created_at_display"] = format_datetime(payment.get("created_at"))
        from app.services.plan_receipts import receipt_filename
        for payment in payments:
            receipt_id = payment.get("id")
            if not receipt_filename(receipt_id):
                receipt_id = payment.get("reference")
            payment["receipt_id"] = receipt_id if receipt_filename(receipt_id) else None
    except ApiError as exc:
        flash(exc.message, "error")
    return render_template(
        "admin/landmark_transactions.html",
        active_page="landmark_transactions",
        payments=payments,
    )


@admin_bp.route("/landmark/transactions/<payment_id>/approve", methods=["POST"])
@admin_required
def landmark_transaction_approve(payment_id):
    token = _admin_token()
    try:
        approve_admin_landmark_payment(token, payment_id)
        flash("Payment approved — plan is now active.", "success")
    except ApiError as exc:
        flash(exc.message, "error")
    return redirect(url_for("admin.landmark_transactions"))


@admin_bp.route("/landmark/transactions/<payment_id>/reject", methods=["POST"])
@admin_required
def landmark_transaction_reject(payment_id):
    token = _admin_token()
    try:
        reason = (request.form.get("reason") or "").strip()
        if len(reason) < 2:
            flash("Enter a reason for this rejection.", "error")
            return redirect(url_for("admin.landmark_transactions"))
        reject_admin_landmark_payment(token, payment_id, reason)
        flash("Payment rejected.", "success")
    except ApiError as exc:
        flash(exc.message, "error")
    return redirect(url_for("admin.landmark_transactions"))


@admin_bp.route("/api/wallets/stats")
@admin_required
def api_wallet_stats():
    token = _admin_token()
    try:
        return jsonify(get_admin_wallet_stats(token))
    except ApiError as exc:
        if exc.status_code == 404:
            try:
                return jsonify(_wallet_stats_fallback(token))
            except ApiError as fallback_exc:
                return jsonify({"message": fallback_exc.message}), fallback_exc.status_code
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/wallets/holders")
@admin_required
def api_wallet_holders():
    search = request.args.get("search", "")
    sort = request.args.get("sort", "balance")
    page = request.args.get("page", 1, type=int)
    limit = request.args.get("limit", 12, type=int)
    try:
        return jsonify(
            get_admin_wallet_holders(
                _admin_token(),
                search=search,
                sort=sort,
                page=page,
                limit=limit,
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/payments/stats")
@admin_required
def api_payment_stats():
    token = _admin_token()
    try:
        return jsonify(get_admin_payment_stats(token))
    except ApiError as exc:
        if exc.status_code == 404:
            try:
                return jsonify(_payment_stats_fallback(token))
            except ApiError as fallback_exc:
                return jsonify({"message": fallback_exc.message}), fallback_exc.status_code
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/payments/transactions")
@admin_required
def api_payment_transactions():
    search = request.args.get("search", "")
    status = request.args.get("status")
    category = request.args.get("category") or request.args.get("type")
    transaction_type = None
    category_values = {
        "ride_payment",
        "wallet_funding",
        "refund",
        "withdrawal",
        "driver_earning",
        "admin_commission",
        "adjustment",
    }
    if category not in category_values:
        transaction_type = category
        category = request.args.get("category")
    date_from = request.args.get("date_from")
    date_to = request.args.get("date_to")
    page = request.args.get("page", 1, type=int)
    limit = request.args.get("limit", 20, type=int)
    try:
        return jsonify(
            get_admin_payment_transactions(
                _admin_token(),
                search=search,
                status=status,
                category=category,
                transaction_type=transaction_type,
                date_from=date_from,
                date_to=date_to,
                page=page,
                limit=limit,
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/payments/settle", methods=["POST"])
@admin_required
def api_payment_settle():
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(
            settle_admin_payments(
                _admin_token(),
                amount_ngn=payload.get("amount_ngn"),
                notes=payload.get("notes"),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/payments/funding-requests")
@admin_required
def api_funding_requests():
    status = request.args.get("status")
    provider = request.args.get("provider")
    page = request.args.get("page", 1, type=int)
    limit = request.args.get("limit", 20, type=int)
    try:
        token = _admin_token()
        data = get_admin_funding_requests(
            token, status=status, provider=provider, page=page, limit=limit,
        )
        # Older API deployments omit names. Resolve only this page's unique
        # account IDs, including JosCity-linked users, through the admin API.
        from concurrent.futures import ThreadPoolExecutor, wait

        def lookup_name(user_id):
            try:
                return user_id, account_display_name(get_admin_user(token, user_id, timeout=(2, 3), max_attempts=1))
            except ApiError:
                return user_id, ""

        missing = {
            row["user_id"] for row in data.get("items", [])
            if isinstance(row, dict) and row.get("user_id") and not account_display_name(row)
        }
        if missing:
            executor = ThreadPoolExecutor(max_workers=4)
            futures = [executor.submit(lookup_name, user_id) for user_id in missing]
            try:
                completed, _ = wait(futures, timeout=3)
                names = dict(future.result() for future in completed)
            finally:
                # Optional profile lookups must never block the funding queue.
                executor.shutdown(wait=False, cancel_futures=True)
            for row in data.get("items", []):
                if isinstance(row, dict) and not account_display_name(row):
                    row["user_name"] = names.get(row.get("user_id"), "")
        return jsonify(
            normalize_funding_list(data)
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/payments/funding-requests/<request_id>", methods=["DELETE"])
@admin_required
def api_delete_funding_request(request_id):
    try:
        return jsonify(delete_admin_funding_request(_admin_token(), request_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/payments/funding-requests/<request_id>/approve", methods=["POST"])
@admin_required
def api_approve_funding_request(request_id):
    try:
        return jsonify(approve_admin_funding_request(_admin_token(), request_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/payments/funding-requests/<request_id>/reject", methods=["POST"])
@admin_required
def api_reject_funding_request(request_id):
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(
            reject_admin_funding_request(
                _admin_token(),
                request_id,
                payload.get("reason", ""),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/payments/withdrawals")
@admin_required
def api_withdrawals():
    status = request.args.get("status")
    page = request.args.get("page", 1, type=int)
    limit = request.args.get("limit", 20, type=int)
    try:
        return jsonify(
            normalize_withdrawal_list(
                get_admin_withdrawals(_admin_token(), status=status, page=page, limit=limit)
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/payments/withdrawals/<withdrawal_id>/approve", methods=["POST"])
@admin_required
def api_approve_withdrawal(withdrawal_id):
    try:
        return jsonify(approve_admin_withdrawal(_admin_token(), withdrawal_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/payments/withdrawals/<withdrawal_id>/mark-paid", methods=["POST"])
@admin_required
def api_mark_withdrawal_paid(withdrawal_id):
    try:
        return jsonify(mark_admin_withdrawal_paid(_admin_token(), withdrawal_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/payments/withdrawals/<withdrawal_id>/reject", methods=["POST"])
@admin_required
def api_reject_withdrawal(withdrawal_id):
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(
            reject_admin_withdrawal(
                _admin_token(),
                withdrawal_id,
                payload.get("reason", ""),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/sos")
@admin_required
def api_sos_list():
    try:
        return jsonify(normalize_sos_list(get_admin_sos_alerts(_admin_token())))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


def _nav_count(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _nav_total(payload):
    if isinstance(payload, dict):
        if payload.get("total") is not None:
            return _nav_count(payload.get("total"))
        if payload.get("pending_count") is not None:
            return _nav_count(payload.get("pending_count"))
        if isinstance(payload.get("requests"), list):
            return len(payload.get("requests") or [])
        if isinstance(payload.get("items"), list):
            return len(payload.get("items") or [])
    if isinstance(payload, list):
        return len(payload)
    return 0


@admin_bp.route("/api/safety-alerts/summary")
@admin_required
def api_safety_alerts_summary():
    """Backward-compatible SOS/accident counts (also included in /api/nav-summary)."""
    data = _build_nav_summary(_admin_token())
    return jsonify(
        {
            "sos_pending": data["sos_pending"],
            "accident_pending": data["accident_pending"],
            "has_alerts": bool(data["sos_pending"] or data["accident_pending"]),
        }
    )


@admin_bp.route("/api/nav-summary")
@admin_required
def api_nav_summary():
    """Sidebar badge counts for pending reviews and queues."""
    return jsonify(_build_nav_summary(_admin_token()))


def _build_nav_summary(token):
    sos_pending = 0
    accident_pending = 0
    drivers_pending = 0
    bike_delivery_pending = 0
    tricycle_pending = 0
    subscriptions_pending = 0
    transactions_pending = 0
    wallets_pending = 0
    payments_pending = 0
    support_pending = 0

    try:
        sos_pending = _nav_count(normalize_sos_list(get_admin_sos_alerts(token)).get("pending_count"))
    except ApiError:
        pass
    try:
        accident_pending = _nav_count(
            normalize_accident_list(get_admin_accident_reports(token)).get("pending_count")
        )
    except ApiError:
        pass

    try:
        car_stats = get_admin_driver_stats(token, vehicle_category="car") or {}
        drivers_pending += _nav_count(car_stats.get("pending_approval"))
    except ApiError:
        pass
    try:
        from app.services.api_client import get_admin_vehicle_inspections

        drivers_pending += _nav_total(
            get_admin_vehicle_inspections(token, status="pending", page=1, limit=1)
        )
    except ApiError:
        pass
    try:
        from app.services.api_client import get_admin_vehicle_changes

        drivers_pending += _nav_total(
            get_admin_vehicle_changes(
                token, status="pending", page=1, limit=1, vehicle_category="car"
            )
        )
    except ApiError:
        pass
    try:
        from app.services.api_client import get_admin_document_edits

        drivers_pending += _nav_total(
            get_admin_document_edits(
                token, status="pending_review", page=1, limit=1, vehicle_category="car"
            )
        )
    except ApiError:
        pass

    try:
        bike_delivery_pending = _nav_total(
            get_admin_bike_delivery_riders(token, status="pending", page=1, limit=1)
        )
    except ApiError:
        pass

    try:
        trike_stats = get_admin_driver_stats(token, vehicle_category="tricycle") or {}
        tricycle_pending += _nav_count(trike_stats.get("pending_approval"))
    except ApiError:
        pass
    try:
        from app.services.api_client import get_admin_document_edits

        tricycle_pending += _nav_total(
            get_admin_document_edits(
                token, status="pending_review", page=1, limit=1, vehicle_category="tricycle"
            )
        )
    except ApiError:
        pass

    try:
        pending_payments = get_admin_landmark_pending_payments(token) or []
        transactions_pending = _nav_total(pending_payments)
        subscriptions_pending = transactions_pending
    except ApiError:
        pass

    try:
        funding = get_admin_funding_requests(token, status="pending", page=1, limit=1) or {}
        payments_pending = _nav_total(funding)
        wallets_pending = payments_pending
    except ApiError:
        pass
    try:
        withdrawals = get_admin_withdrawals(token, status="pending", page=1, limit=1) or {}
        wallets_pending += _nav_total(withdrawals)
    except (ApiError, TypeError):
        pass

    try:
        tickets = get_admin_support_tickets(token, status="open", page=1, limit=1) or {}
        support_pending = _nav_total(tickets)
        if support_pending == 0:
            tickets = get_admin_support_tickets(token, status="pending", page=1, limit=1) or {}
            support_pending = _nav_total(tickets)
    except ApiError:
        pass

    return {
        "sos_pending": sos_pending,
        "accident_pending": accident_pending,
        "drivers_pending": drivers_pending,
        "bike_delivery_pending": bike_delivery_pending,
        "tricycle_pending": tricycle_pending,
        "subscriptions_pending": subscriptions_pending,
        "transactions_pending": transactions_pending,
        "payments_pending": payments_pending,
        "wallets_pending": wallets_pending,
        "support_pending": support_pending,
        "has_alerts": bool(sos_pending or accident_pending),
    }


@admin_bp.route("/api/sos/<sos_id>/acknowledge", methods=["POST"])
@admin_required
def api_sos_acknowledge(sos_id):
    try:
        return jsonify(acknowledge_admin_sos(_admin_token(), sos_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/sos/<sos_id>/resolve", methods=["POST"])
@admin_required
def api_sos_resolve(sos_id):
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(
            resolve_admin_sos(
                _admin_token(),
                sos_id,
                status=payload.get("status", "resolved"),
                violation_fee_ngn=payload.get("violation_fee_ngn"),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/accidents")
@admin_required
def api_accidents_list():
    try:
        return jsonify(normalize_accident_list(get_admin_accident_reports(_admin_token())))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/accidents/<report_id>/acknowledge", methods=["POST"])
@admin_required
def api_accident_acknowledge(report_id):
    try:
        return jsonify(acknowledge_admin_accident(_admin_token(), report_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/accidents/<report_id>/resolve", methods=["POST"])
@admin_required
def api_accident_resolve(report_id):
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(
            resolve_admin_accident(
                _admin_token(),
                report_id,
                status_value=payload.get("status", "resolved"),
                violation_fee_ngn=payload.get("violation_fee_ngn"),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/reports/trips")
@admin_required
def api_report_trips():
    try:
        data = get_admin_report_trips(
            _admin_token(),
            date_from=request.args.get("date_from"),
            date_to=request.args.get("date_to"),
            status=request.args.get("status"),
            city=request.args.get("city"),
            service_tier=request.args.get("service_tier"),
            vehicle_category=request.args.get("vehicle_category"),
            page=request.args.get("page", 1, type=int),
            limit=request.args.get("limit", 50, type=int),
        )
        return jsonify(normalize_report_list(data, report_type="trips"))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/reports/drivers")
@admin_required
def api_report_drivers():
    try:
        data = get_admin_report_drivers(
            _admin_token(),
            status=request.args.get("status"),
            service_tier=request.args.get("service_tier"),
            vehicle_category=request.args.get("vehicle_category"),
            city=request.args.get("city"),
            rating_min=request.args.get("rating_min", type=float),
            page=request.args.get("page", 1, type=int),
            limit=request.args.get("limit", 50, type=int),
        )
        return jsonify(normalize_report_list(data, report_type="drivers"))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/reports/users")
@admin_required
def api_report_users():
    try:
        data = get_admin_report_users(
            _admin_token(),
            status=request.args.get("status"),
            date_from=request.args.get("date_from"),
            date_to=request.args.get("date_to"),
            search=request.args.get("search", ""),
            page=request.args.get("page", 1, type=int),
            limit=request.args.get("limit", 50, type=int),
        )
        return jsonify(normalize_report_list(data, report_type="users"))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/trips/map")
@admin_required
def api_trips_map():
    try:
        return jsonify(_normalize_live_trips_payload(get_admin_live_trips(_admin_token())))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(live_trips_to_map([]))


@admin_bp.route("/api/trips")
@admin_required
def api_trips():
    status = request.args.get("status", "all")
    page = request.args.get("page", 1, type=int)
    limit = request.args.get("limit", 20, type=int)
    # The BFF filters authoritatively (backend status filtering is unreliable), so
    # for any specific tab fetch a broad pool and trim after filtering.
    is_filtered = status in {"active", "completed", "cancelled"}
    fetch_status = "all" if is_filtered else status
    fetch_limit = max(limit, 100) if is_filtered else limit
    try:
        data = get_admin_trips(_admin_token(), status=fetch_status, page=page, limit=fetch_limit)
        normalized = normalize_admin_trips_list(data, status_filter=status)
        if is_filtered:
            normalized["trips"] = normalized["trips"][:limit]
        return jsonify(normalized)
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/rides/<ride_id>/cancel", methods=["POST"])
@admin_required
def api_cancel_ride(ride_id):
    payload = request.get_json(silent=True) or {}
    reason = (payload.get("reason") or "").strip()
    if not reason:
        return jsonify({"message": "A cancellation reason is required."}), 422
    try:
        from app.services.api_client import cancel_admin_ride

        return jsonify(cancel_admin_ride(_admin_token(), ride_id, reason=reason))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/drivers/stats")
@admin_required
def api_driver_stats():
    try:
        return jsonify(get_admin_driver_stats(_admin_token(), vehicle_category=request.args.get("vehicle_category")))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/drivers")
@admin_required
def api_drivers():
    search = request.args.get("search", "")
    status = request.args.get("status")
    page = request.args.get("page", 1, type=int)
    limit = request.args.get("limit", 20, type=int)
    vehicle_category = request.args.get("vehicle_category")
    try:
        return jsonify(
            get_admin_drivers(
                _admin_token(),
                search=search,
                status=status,
                page=page,
                limit=limit,
                vehicle_category=vehicle_category,
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/drivers/<driver_id>")
@admin_required
def api_driver_detail(driver_id):
    try:
        return jsonify(get_admin_driver(_admin_token(), driver_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/drivers/<driver_id>/status", methods=["PATCH"])
@admin_required
def api_driver_status(driver_id):
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(
            update_admin_driver_status(
                _admin_token(),
                driver_id,
                payload.get("status"),
                reason=payload.get("reason"),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/drivers/<driver_id>/unlock", methods=["POST"])
@admin_required
def api_driver_unlock(driver_id):
    try:
        return jsonify(unlock_admin_driver(_admin_token(), driver_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/drivers/<driver_id>", methods=["DELETE"])
@admin_required
def api_delete_driver(driver_id):
    try:
        delete_admin_driver(_admin_token(), driver_id)
        return "", 204
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/vehicle-changes")
@admin_required
def api_vehicle_changes():
    try:
        from app.services.api_client import get_admin_vehicle_changes

        return jsonify(
            get_admin_vehicle_changes(
                _admin_token(),
                status=request.args.get("status", "pending"),
                page=int(request.args.get("page", 1)),
                limit=int(request.args.get("limit", 20)),
                vehicle_category=request.args.get("vehicle_category"),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/vehicle-changes/<request_id>")
@admin_required
def api_vehicle_change_detail(request_id):
    try:
        from app.services.api_client import get_admin_vehicle_change

        return jsonify(get_admin_vehicle_change(_admin_token(), request_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/vehicle-changes/<request_id>/approve", methods=["POST"])
@admin_required
def api_approve_vehicle_change(request_id):
    try:
        from app.services.api_client import approve_admin_vehicle_change

        return jsonify(approve_admin_vehicle_change(_admin_token(), request_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/vehicle-changes/<request_id>/reject", methods=["POST"])
@admin_required
def api_reject_vehicle_change(request_id):
    payload = request.get_json(silent=True) or {}
    try:
        from app.services.api_client import reject_admin_vehicle_change

        return jsonify(
            reject_admin_vehicle_change(
                _admin_token(),
                request_id,
                reason=payload.get("reason"),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/vehicle-inspections")
@admin_required
def api_vehicle_inspections():
    try:
        from app.services.api_client import get_admin_vehicle_inspections

        return jsonify(
            get_admin_vehicle_inspections(
                _admin_token(),
                status=request.args.get("status", "pending"),
                page=int(request.args.get("page", 1)),
                limit=int(request.args.get("limit", 20)),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/vehicle-inspections/<request_id>")
@admin_required
def api_vehicle_inspection_detail(request_id):
    try:
        from app.services.api_client import get_admin_vehicle_inspection

        return jsonify(get_admin_vehicle_inspection(_admin_token(), request_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/vehicle-inspections/<request_id>/complete", methods=["POST"])
@admin_required
def api_complete_vehicle_inspection(request_id):
    payload = request.get_json(silent=True) or {}
    try:
        from app.services.api_client import complete_admin_vehicle_inspection

        return jsonify(
            complete_admin_vehicle_inspection(
                _admin_token(),
                request_id,
                service_tier=payload.get("service_tier"),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/document-edits")
@admin_required
def api_document_edits():
    try:
        from app.services.api_client import get_admin_document_edits

        return jsonify(
            get_admin_document_edits(
                _admin_token(),
                status=request.args.get("status", "pending_review"),
                page=request.args.get("page", 1, type=int),
                limit=request.args.get("limit", 20, type=int),
                vehicle_category=request.args.get("vehicle_category"),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/document-edits/<request_id>/approve", methods=["POST"])
@admin_required
def api_approve_document_edit(request_id):
    try:
        from app.services.api_client import approve_admin_document_edit

        return jsonify(approve_admin_document_edit(_admin_token(), request_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/document-edits/<request_id>/reject", methods=["POST"])
@admin_required
def api_reject_document_edit(request_id):
    payload = request.get_json(silent=True) or {}
    try:
        from app.services.api_client import reject_admin_document_edit

        return jsonify(
            reject_admin_document_edit(_admin_token(), request_id, reason=payload.get("reason"))
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/bike-delivery/stats")
@admin_required
def api_bike_delivery_stats():
    try:
        return jsonify(get_admin_bike_delivery_stats(_admin_token()))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(EMPTY_BIKE_DELIVERY_STATS)


@admin_bp.route("/api/bike-delivery/pricing")
@admin_required
def api_bike_delivery_pricing():
    try:
        return jsonify(normalize_bike_pricing(get_admin_bike_delivery_pricing(_admin_token())))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(normalize_bike_pricing(EMPTY_BIKE_DELIVERY_PRICING))


@admin_bp.route("/api/bike-delivery/zones")
@admin_required
def api_bike_delivery_zones():
    try:
        return jsonify(get_admin_bike_delivery_zones(_admin_token()))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(EMPTY_BIKE_DELIVERY_ZONES)


@admin_bp.route("/api/bike-delivery/riders", methods=["GET"])
@admin_required
def api_bike_delivery_riders():
    search = request.args.get("search", "")
    status = request.args.get("status")
    page = request.args.get("page", 1, type=int)
    limit = request.args.get("limit", 20, type=int)
    try:
        return jsonify(
            normalize_bike_riders_list(
                get_admin_bike_delivery_riders(
                    _admin_token(), search=search, status=status, page=page, limit=limit
                )
            )
        )
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        payload = dict(EMPTY_BIKE_DELIVERY_RIDERS)
        payload["page"] = page
        payload["limit"] = limit
        return jsonify(normalize_bike_riders_list(payload))


@admin_bp.route("/api/bike-delivery/riders", methods=["POST"])
@admin_required
def api_bike_delivery_onboard():
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(normalize_bike_rider(onboard_admin_bike_rider(_admin_token(), payload))), 201
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/bike-delivery/riders/<rider_id>")
@admin_required
def api_bike_delivery_rider_detail(rider_id):
    try:
        return jsonify(normalize_bike_rider(get_admin_bike_delivery_rider(_admin_token(), rider_id)))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/bike-delivery/riders/<rider_id>/status", methods=["PATCH"])
@admin_required
def api_bike_delivery_rider_status(rider_id):
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(
            normalize_bike_rider(
                update_admin_bike_rider_status(
                    _admin_token(),
                    rider_id,
                    payload.get("status"),
                    reason=payload.get("reason"),
                )
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/bike-delivery/dispatch/config")
@admin_required
def api_bike_delivery_dispatch_config():
    try:
        return jsonify(get_admin_dispatch_config(_admin_token()))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/bike-delivery/dispatch/config", methods=["PUT"])
@admin_required
def api_bike_delivery_dispatch_config_update():
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(update_admin_dispatch_config(_admin_token(), payload))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/bike-delivery/dispatch/monitor")
@admin_required
def api_bike_delivery_dispatch_monitor():
    try:
        return jsonify(get_admin_dispatch_monitor(_admin_token()))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/bike-delivery/dispatch/analytics")
@admin_required
def api_bike_delivery_dispatch_analytics():
    try:
        return jsonify(
            get_admin_dispatch_analytics(
                _admin_token(),
                date_from=request.args.get("from"),
                date_to=request.args.get("to"),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/bike-delivery/dispatch/drivers/<driver_id>/restriction", methods=["POST"])
@admin_required
def api_bike_delivery_dispatch_restriction(driver_id):
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(
            restrict_admin_dispatch_driver(
                _admin_token(),
                driver_id,
                bool(payload.get("restricted")),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/bike-delivery/dispatch/reassign", methods=["POST"])
@admin_required
def api_bike_delivery_dispatch_reassign():
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(
            reassign_admin_dispatch(
                _admin_token(),
                payload.get("ride_id"),
                payload.get("driver_id"),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/users")
@admin_required
def api_users():
    search = request.args.get("search", "")
    status = request.args.get("status")
    page = request.args.get("page", 1, type=int)
    limit = request.args.get("limit", 20, type=int)
    try:
        return jsonify(get_admin_users(_admin_token(), search=search, status=status, page=page, limit=limit))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/users/invite-admin", methods=["POST"])
@admin_required
def api_invite_admin():
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(
            invite_admin_user(
                _admin_token(),
                payload.get("name", ""),
                payload.get("email", ""),
                payload.get("password", ""),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/users/<user_id>")
@admin_required
def api_user_detail(user_id):
    try:
        return jsonify(get_admin_user(_admin_token(), user_id))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/users/<user_id>/status", methods=["PATCH"])
@admin_required
def api_user_status(user_id):
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(
            update_admin_user_status(
                _admin_token(),
                user_id,
                payload.get("status"),
                reason=payload.get("reason"),
            )
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/users/<user_id>", methods=["DELETE"])
@admin_required
def api_delete_user(user_id):
    try:
        delete_admin_user(_admin_token(), user_id)
        return "", 204
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/revenue")
@admin_required
def api_revenue():
    period = request.args.get("period", "1Y")
    try:
        return jsonify(normalize_revenue(get_admin_revenue(_admin_token(), period), period))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(normalize_revenue([], period))


@admin_bp.route("/api/ride-tiers")
@admin_required
def api_ride_tiers():
    try:
        return jsonify(normalize_ride_tiers(get_admin_ride_tiers(_admin_token())))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(normalize_ride_tiers({}))


@admin_bp.route("/api/live-trips")
@admin_required
def api_live_trips():
    try:
        return jsonify(_normalize_live_trips_payload(get_admin_live_trips(_admin_token())))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(live_trips_to_map([]))


@admin_bp.route("/api/stats")
@admin_required
def api_stats():
    try:
        return jsonify(normalize_dashboard_stats(get_admin_stats(_admin_token())))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        if exc.status_code == 404:
            return jsonify(EMPTY_STATS)
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/support/tickets")
@admin_required
def api_support_tickets():
    status = request.args.get("status")
    search = request.args.get("search", "")
    page = request.args.get("page", 1, type=int)
    limit = request.args.get("limit", 20, type=int)
    try:
        return jsonify(
            get_admin_support_tickets(_admin_token(), status=status, search=search, page=page, limit=limit)
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/support/sla")
@admin_required
def api_support_sla():
    try:
        return jsonify(get_admin_support_sla(_admin_token()))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/support/agents")
@admin_required
def api_support_agents():
    try:
        return jsonify(get_admin_support_agents(_admin_token()))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/support/tickets/<ticket_id>", methods=["PATCH"])
@admin_required
def api_support_ticket_update(ticket_id):
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(update_admin_support_ticket(_admin_token(), ticket_id, payload))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/notifications/ops")
@admin_required
def api_ops_notifications():
    severity = request.args.get("severity")
    page = request.args.get("page", 1, type=int)
    limit = request.args.get("limit", 50, type=int)
    try:
        return jsonify(
            get_admin_ops_notifications(_admin_token(), severity=severity, page=page, limit=limit)
        )
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/notifications/ops/mark-all-read", methods=["POST"])
@admin_required
def api_ops_mark_all_read():
    try:
        return jsonify(mark_admin_ops_notifications_read(_admin_token()))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/notifications/ops/settings")
@admin_required
def api_ops_notification_settings():
    try:
        return jsonify(get_admin_ops_notification_settings(_admin_token()))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/notifications/ops/settings", methods=["PATCH"])
@admin_required
def api_ops_notification_settings_update():
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(update_admin_ops_notification_settings(_admin_token(), payload))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/analytics/daily-rides")
@admin_required
def api_analytics_daily_rides():
    days = request.args.get("days", 14, type=int)
    try:
        return jsonify(normalize_daily_rides(get_admin_analytics_daily_rides(_admin_token(), days=days)))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(normalize_daily_rides({}))


@admin_bp.route("/api/analytics/success-rate")
@admin_required
def api_analytics_success_rate():
    try:
        return jsonify(normalize_success_rate(get_admin_analytics_success_rate(_admin_token())))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(normalize_success_rate({}))


@admin_bp.route("/api/analytics/growth")
@admin_required
def api_analytics_growth():
    try:
        return jsonify(normalize_growth(get_admin_analytics_growth(_admin_token())))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(normalize_growth({}))


@admin_bp.route("/api/analytics/cities")
@admin_required
def api_analytics_cities():
    try:
        return jsonify(normalize_city_performance(get_admin_analytics_cities(_admin_token())))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(normalize_city_performance([]))


@admin_bp.route("/api/analytics/tier-split")
@admin_required
def api_analytics_tier_split():
    try:
        return jsonify(normalize_ride_tiers(get_admin_ride_tiers(_admin_token())))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(normalize_ride_tiers({}))


@admin_bp.route("/api/analytics/heatmap")
@admin_required
def api_analytics_heatmap():
    city = request.args.get("city") or "Lagos"
    try:
        data = get_admin_analytics_heatmap(_admin_token(), city=city)
        return jsonify(normalize_heatmap(data))
    except ApiError as exc:
        if exc.status_code in {401, 403}:
            return jsonify({"message": exc.message}), exc.status_code
        return jsonify(normalize_heatmap({"city": city, "cols": 11, "cells": [], "max_value": 0}))


@admin_bp.route("/api/settings/platform")
@admin_required
def api_platform_settings():
    try:
        return jsonify(get_admin_platform_settings(_admin_token()))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/settings/platform", methods=["PATCH"])
@admin_required
def api_platform_settings_update():
    payload = request.get_json(silent=True) or {}
    try:
        data = update_admin_platform_settings(_admin_token(), payload)
        invalidate_landing_cache()
        return jsonify(data)
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/settings/bike-delivery")
@admin_required
def api_bike_delivery_settings():
    try:
        return jsonify(get_admin_bike_delivery_settings(_admin_token()))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/settings/bike-delivery", methods=["PATCH"])
@admin_required
def api_bike_delivery_settings_update():
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(update_admin_bike_delivery_settings(_admin_token(), payload))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/settings/landing-page")
@admin_required
def api_landing_page_settings():
    try:
        return jsonify(merge_landing_page(get_admin_landing_page(_admin_token())))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/api/settings/landing-page", methods=["PATCH"])
@admin_required
def api_landing_page_settings_update():
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify(merge_landing_page(update_admin_landing_page(_admin_token(), payload)))
    except ApiError as exc:
        return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/logout")
def logout():
    session.pop("owner_token", None)
    session.pop("owner_email", None)
    session.pop("owner_csrf", None)
    session.pop("admin_token", None)
    session.pop("admin_email", None)
    revoke_admin_entry()
    flash("Signed out of admin portal.", "success")
    return redirect(url_for("main.home"))


def owner_required(view):
    @wraps(view)
    def wrapped(**kwargs):
        if not session.get("owner_token") or not has_admin_entry():
            if "/api/" in request.path:
                return jsonify({"message": "Owner sign-in required."}), 401
            return redirect(url_for("admin.login_page"))
        return view(**kwargs)
    return wrapped


def _owner_api_error(exc):
    if exc.status_code in {401, 403}:
        session.pop("owner_token", None)
        session.pop("owner_email", None)
        session.pop("owner_csrf", None)
    return jsonify({"message": exc.message}), exc.status_code


@admin_bp.route("/owner")
@owner_required
def owner_dashboard():
    session.setdefault("owner_csrf", secrets.token_urlsafe(32))
    response = render_template("admin/owner.html", owner_csrf=session["owner_csrf"])
    return response, 200, {"Cache-Control": "no-store"}


@admin_bp.route("/owner/api/overview")
@owner_required
def owner_overview():
    try:
        return jsonify(get_owner_overview(session["owner_token"])), 200, {"Cache-Control": "no-store"}
    except ApiError as exc:
        return _owner_api_error(exc)


@admin_bp.route("/owner/api/call-system", methods=["GET", "PUT"])
@owner_required
def owner_call_system():
    try:
        if request.method == "GET":
            result = get_owner_call_system(session["owner_token"])
        else:
            supplied = request.headers.get("X-Owner-CSRF", "")
            expected = session.get("owner_csrf", "")
            if not expected or not hmac.compare_digest(supplied, expected):
                return jsonify({"message": "Refresh the dashboard and try again."}), 403
            payload = request.get_json(silent=True) or {}
            if type(payload.get("paused")) is not bool or set(payload) != {"paused"}:
                return jsonify({"message": "paused must be true or false."}), 422
            result = set_owner_call_system(session["owner_token"], payload["paused"])
        return jsonify(result), 200, {"Cache-Control": "no-store"}
    except ApiError as exc:
        return _owner_api_error(exc)


@admin_bp.route("/landmark/transactions/<payment_id>/receipt")
@admin_required
def landmark_transaction_receipt(payment_id):
    from flask import abort, send_from_directory
    from app.services.plan_receipts import receipt_dir, receipt_filename
    filename = receipt_filename(payment_id)
    if not filename:
        abort(404)
    response = send_from_directory(receipt_dir(), filename, as_attachment=True, download_name="transfer-receipt" + __import__("pathlib").Path(filename).suffix)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
