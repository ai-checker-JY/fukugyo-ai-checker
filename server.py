from flask import Flask, request, jsonify, session, send_from_directory
from flask_wtf.csrf import CSRFProtect
from flask_wtf.csrf import generate_csrf
from flask_bcrypt import Bcrypt
import sqlite3
import uuid
import os
from flask_cors import CORS
from dotenv import load_dotenv
from openai import OpenAI
from datetime import datetime
import stripe

load_dotenv()
stripe.api_key = os.getenv("STRIPE_SECRET_KEY")
STRIPE_BASIC_PRICE_ID = os.getenv("STRIPE_BASIC_PRICE_ID")
STRIPE_PREMIUM_PRICE_ID = os.getenv("STRIPE_PREMIUM_PRICE_ID")
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET")
client = OpenAI()

app = Flask(__name__)
csrf = CSRFProtect(app)
bcrypt = Bcrypt(app)

app.secret_key = os.getenv("FLASK_SECRET_KEY")
app.config["SESSION_COOKIE_SECURE"] = os.getenv("RENDER") == "true"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

if not app.secret_key:
    raise RuntimeError("FLASK_SECRET_KEYが設定されていません")

CORS(app, supports_credentials=True)
def get_db_connection():
    database_url = os.getenv("DATABASE_URL")

    if database_url:
        import psycopg
        return psycopg.connect(database_url)

    return sqlite3.connect("usage.db")


def init_db():
    with get_db_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS usage (
                user_id TEXT NOT NULL,
                month TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, month)
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                plan TEXT NOT NULL DEFAULT 'free',
                stripe_customer_id TEXT,
                stripe_subscription_id TEXT
            )
        """)


init_db()


def get_user_id():
    if "user_id" not in session:
        session["user_id"] = str(uuid.uuid4())

    return session["user_id"]
def get_user_plan(user_id):
    database_url = os.getenv("DATABASE_URL")

    with get_db_connection() as conn:
        if database_url:
            user = conn.execute(
                "SELECT plan FROM users WHERE id = %s",
                (user_id,)
            ).fetchone()
        else:
            user = conn.execute(
                "SELECT plan FROM users WHERE id = ?",
                (user_id,)
            ).fetchone()

    return user[0] if user else "free"

def get_usage_count(user_id):
    month = datetime.now().strftime("%Y-%m")
    database_url = os.getenv("DATABASE_URL")

    with get_db_connection() as conn:
        if database_url:
            cursor = conn.execute(
                "SELECT count FROM usage WHERE user_id = %s AND month = %s",
                (user_id, month)
            )
        else:
            cursor = conn.execute(
                "SELECT count FROM usage WHERE user_id = ? AND month = ?",
                (user_id, month)
            )

        row = cursor.fetchone()

    return row[0] if row else 0


def increment_usage_count(user_id):
    month = datetime.now().strftime("%Y-%m")
    database_url = os.getenv("DATABASE_URL")

    with get_db_connection() as conn:
        if database_url:
            conn.execute("""
                INSERT INTO usage (user_id, month, count)
                VALUES (%s, %s, 1)
                ON CONFLICT(user_id, month)
                DO UPDATE SET count = usage.count + 1
            """, (user_id, month))
        else:
            conn.execute("""
                INSERT INTO usage (user_id, month, count)
                VALUES (?, ?, 1)
                ON CONFLICT(user_id, month)
                DO UPDATE SET count = count + 1
            """, (user_id, month))


@app.route("/")
def home():
    response = send_from_directory(".", "index.html")
    response.headers["Cache-Control"] = "no-store"
    return response

@app.route("/privacy")
def privacy():
    response = send_from_directory(".", "privacy.html")
    response.headers["Cache-Control"] = "no-store"
    return response

@app.route("/terms")
def terms():
    response = send_from_directory(".", "terms.html")
    response.headers["Cache-Control"] = "no-store"
    return response

@app.route("/law")
def law():
    response = send_from_directory(".", "law.html")
    response.headers["Cache-Control"] = "no-store"
    return response

@app.route("/csrf-token")
def csrf_token():
    return jsonify({"csrf_token": generate_csrf()})


@app.route("/usage")
def usage():
    user_id = get_user_id()
    count = get_usage_count(user_id)
    plan = get_user_plan(user_id)

    limits = {
        "free": 3,
        "basic": 30,
        "premium": 100
    }

    limit = limits.get(plan, 3)

    return jsonify({
        "count": count,
        "limit": limit,
        "remaining": max(0, limit - count),
        "plan": plan
    })

@app.route("/check", methods=["POST"])
def check():
    data = request.get_json()
    text = data.get("text", "")

    if not isinstance(text, str) or not text.strip():
        return jsonify({"warnings": ["文章を入力してください。"]}), 400

    if len(text) > 10000:
        return jsonify({"warnings": ["文章は10,000文字以内で入力してください。"]}), 400

    user_id = get_user_id()
    usage_count = get_usage_count(user_id)

    plan = get_user_plan(user_id)

    limits = {
        "free": 3,
        "basic": 30,
        "premium": 100
    }

    limit = limits.get(plan, 3)

    if usage_count >= limit:
        return jsonify({
            "warnings": [
                f"今月の利用回数（{limit}回）を使い切りました。"
            ]
        }), 429

    try:
        response = client.responses.create(
            model="gpt-6-luna",
            instructions="""
あなたは副業案件のリスク確認アシスタントです。
入力された文章を読み、初心者にも分かる日本語で分析してください。

高額な初期費用、必ず儲かるという断言、
過度な収益アピール、仕事内容の不明確さ、
契約を急がせる表現などを確認してください。

最初の行に必ず危険度を表示してください。
危険度は「高」「中」「低」の3段階です。

判断基準：
高：詐欺や金銭的トラブルにつながる可能性が高い表現がある
中：確認が必要な不明点や注意点がある
次の場合は、危険度を原則「中」にしてください。
・仕事内容の詳細が登録後まで分からない
・報酬の条件や支払い方法が不明確
・専用サイトへの登録を求められるが、運営会社が不明
・契約内容や個人情報の取り扱いが確認できない

不明点が複数ある場合は、危険度を「低」にしないでください。
ただし、仕事内容・報酬額・支払時期・納期・初期費用の有無が明確で、詐欺的な表現や高額費用、契約を急かす表現がない場合、支払方法や個人情報の詳細が未記載という理由だけで危険度を「中」にしないでください。その場合は原則「低」とし、未記載事項は確認ポイントとして説明してください。
ただし、危険度は文章に書かれた情報をもとに慎重に判断してください。
低：大きな危険サインは見つからない

2行目以降に、確認できた注意点を最大5個、
箇条書きで説明してください。

注意点がない場合も、その旨を説明してください。
最後に必ず「この結果は安全を保証するものではありません」と伝えてください。
断定や決めつけは避けてください。
さらに、分析結果を初心者にも分かりやすくするため、
次の内容を必ず含めてください。

・危険な理由を具体的に説明する
・契約前に確認すべきことを説明する
・初心者が取るべき具体的な行動を提案する
・安全そうな案件でも確認すべき点を伝える

最後に必ず総合アドバイスを1〜2文で追加してください。
根拠のない断定はしないでください。""",
            input=text,
         max_output_tokens=600   
        )

        result_text = response.output_text
        warnings = [
            line.strip().lstrip("・- ")
            for line in result_text.splitlines()
            if line.strip()
        ]

        increment_usage_count(user_id)

        return jsonify({
    "warnings": warnings,
    "analysis": result_text,
    "message": "AIによる確認が完了しました。"
})

    except Exception as e:
        print("AIエラー:", str(e))
        return jsonify({
            "warnings": ["AIとの接続に失敗しました。APIキーや利用設定を確認してください。"]
        }), 500


@app.route("/register", methods=["POST"])
def register():
    data = request.get_json() or {}

    email = data.get("email", "").strip().lower()
    password = data.get("password", "")

    if not email or "@" not in email or len(email) > 254:
        return jsonify({"message": "正しいメールアドレスを入力してください。"}), 400

    if not isinstance(password, str) or len(password) < 12 or len(password) > 72:
        return jsonify({"message": "パスワードは12文字以上72文字以下にしてください。"}), 400

    user_id = str(uuid.uuid4())
    password_hash = bcrypt.generate_password_hash(password).decode("utf-8")

    try:
        with get_db_connection() as conn:
            if os.getenv("DATABASE_URL"):
                conn.execute(
                    """
                    INSERT INTO users (id, email, password_hash)
                    VALUES (%s, %s, %s)
                    """,
                    (user_id, email, password_hash)
                )
            else:
                conn.execute(
                    """
                    INSERT INTO users (id, email, password_hash)
                    VALUES (?, ?, ?)
                    """,
                    (user_id, email, password_hash)
                )

        session.clear()
        session["user_id"] = user_id
        return jsonify({"message": "登録できました。"}), 201

    except Exception as e:
        print("登録エラー:", str(e))
        return jsonify({"message": "登録できませんでした。メールアドレスを確認してください。"}), 400

@app.route("/login", methods=["POST"])
def login():
    data = request.get_json() or {}

    email = data.get("email", "").strip().lower()
    password = data.get("password", "")

    if not email or not isinstance(password, str):
        return jsonify({"message": "メールアドレスとパスワードを確認してください。"}), 400

    try:
        with get_db_connection() as conn:
            if os.getenv("DATABASE_URL"):
                user = conn.execute(
                    "SELECT id, password_hash FROM users WHERE email = %s",
                    (email,)
                ).fetchone()
            else:
                user = conn.execute(
                    "SELECT id, password_hash FROM users WHERE email = ?",
                    (email,)
                ).fetchone()

        if not user or not bcrypt.check_password_hash(user[1], password):
            return jsonify({"message": "メールアドレスまたはパスワードが違います。"}), 401

        session.clear()
        session["user_id"] = user[0]

        return jsonify({"message": "ログインしました。"})

    except Exception as e:
        print("ログインエラー:", str(e))
        return jsonify({"message": "ログインに失敗しました。"}), 500
@app.route("/create-portal-session", methods=["POST"])
@csrf.exempt
def create_portal_session():
    if "user_id" not in session:
        return jsonify({"error": "ログインしてください。"}), 401

    user_id = session["user_id"]
    database_url = os.getenv("DATABASE_URL")

    with get_db_connection() as conn:
        if database_url:
            user = conn.execute(
                "SELECT stripe_customer_id FROM users WHERE id = %s",
                (user_id,)
            ).fetchone()
        else:
            user = conn.execute(
                "SELECT stripe_customer_id FROM users WHERE id = ?",
                (user_id,)
            ).fetchone()

    if not user or not user[0]:
        return jsonify({"error": "有料プランの契約情報が見つかりません。"}), 400

    portal_session = stripe.billing_portal.Session.create(
        customer=user[0],
        return_url=request.host_url
    )

    return jsonify({"url": portal_session.url})
@app.route("/create-checkout-session", methods=["POST"])
def create_checkout_session():
    if "user_id" not in session:
        return jsonify({"error": "ログインしてください。"}), 401

    data = request.get_json() or {}
    plan = data.get("plan")

    prices = {
        "basic": STRIPE_BASIC_PRICE_ID,
        "premium": STRIPE_PREMIUM_PRICE_ID
    }

    price_id = prices.get(plan)

    if not price_id:
        return jsonify({"error": "プランが正しくありません。"}), 400

    if not stripe.api_key or not price_id:
        return jsonify({"error": "Stripeの設定を確認してください。"}), 500

    user_id = session["user_id"]

    database_url = os.getenv("DATABASE_URL")

    with get_db_connection() as conn:
        if database_url:
            user = conn.execute(
                "SELECT email FROM users WHERE id = %s",
                (user_id,)
            ).fetchone()
        else:
            user = conn.execute(
                "SELECT email FROM users WHERE id = ?",
                (user_id,)
            ).fetchone()

    if not user:
        return jsonify({"error": "ユーザーが見つかりません。"}), 404

    checkout_session = stripe.checkout.Session.create(
        mode="subscription",
        managed_payments={"enabled": False},
        customer_email=user[0],
        line_items=[{
            "price": price_id,
            "quantity": 1
        }],
        metadata={
            "user_id": user_id,
            "plan": plan
        },
        subscription_data={
            "metadata": {
                "user_id": user_id,
                "plan": plan
            }
        },
        success_url=request.host_url + "?checkout=success",
        cancel_url=request.host_url + "?checkout=cancel"
    )

    return jsonify({"url": checkout_session.url})
@app.route("/stripe-webhook", methods=["POST"])
@csrf.exempt
def stripe_webhook():
    payload = request.get_data()
    signature = request.headers.get("Stripe-Signature")

    try:
        event = stripe.Webhook.construct_event(
            payload,
            signature,
            STRIPE_WEBHOOK_SECRET
        )
    except Exception:
        return jsonify({"error": "Webhookの署名確認に失敗しました。"}), 400

    if event["type"] == "checkout.session.completed":
        checkout = event["data"]["object"].to_dict()

        user_id = checkout.get("metadata", {}).get("user_id")
        plan = checkout.get("metadata", {}).get("plan")

        if not user_id or plan not in ["basic", "premium"]:
            return jsonify({"error": "ユーザー情報が確認できません。"}), 400

        customer_id = checkout.get("customer")
        subscription_id = checkout.get("subscription")

        database_url = os.getenv("DATABASE_URL")

        with get_db_connection() as conn:
            if database_url:
                conn.execute(
                    """
                    UPDATE users
                    SET plan = %s,
                        stripe_customer_id = %s,
                        stripe_subscription_id = %s
                    WHERE id = %s
                    """,
                    (plan, customer_id, subscription_id, user_id)
                )
            else:
                conn.execute(
                    """
                    UPDATE users
                    SET plan = ?,
                        stripe_customer_id = ?,
                        stripe_subscription_id = ?
                    WHERE id = ?
                    """,
                    (plan, customer_id, subscription_id, user_id)
                )
    elif event["type"] == "customer.subscription.deleted":
        subscription = event["data"]["object"].to_dict()

        user_id = subscription.get("metadata", {}).get("user_id")
        subscription_id = subscription.get("id")

        if user_id and subscription_id:
            database_url = os.getenv("DATABASE_URL")

            with get_db_connection() as conn:
                if database_url:
                    conn.execute(
                        """
                        UPDATE users
                        SET plan = 'free',
                            stripe_subscription_id = NULL
                        WHERE id = %s
                          AND stripe_subscription_id = %s
                        """,
                        (user_id, subscription_id)
                    )
                else:
                    conn.execute(
                        """
                        UPDATE users
                        SET plan = 'free',
                            stripe_subscription_id = NULL
                        WHERE id = ?
                          AND stripe_subscription_id = ?
                        """,
                        (user_id, subscription_id)
                    )
    return jsonify({"received": True}), 200

@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"message": "ログアウトしました。"})
    
if __name__ == "__main__":
    app.run(debug=False, port=5000)
