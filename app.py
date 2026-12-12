
import os
import logging
import requests
import psycopg2

from flask import Flask, request, jsonify
from psycopg2.extras import RealDictCursor

# =====================================
# CONFIGURAÇÕES
# =====================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))

DATABASE_URL = os.getenv("DATABASE_URL", "")

PAYMENT_URL = os.getenv(
    "PAYMENT_URL",
    "https://nubank.com.br/cobrar/dwgc/6b1b9a0a-99c8-4b3e-a878-a2e3f17792a0"
)

STORAGE_CHANNEL_ID = int(
    os.getenv("STORAGE_CHANNEL_ID", "-1005703342961")
)

WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")

PRICE = "15,00"

FILES = [
    (10, "GTA Mobile Completo"),
    (9, "GTA Mobile Lite"),
    (7, "Arquivo extra"),
    (8, "Vídeo de instalação"),
]

app = Flask(__name__)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# =====================================
# TELEGRAM
# =====================================

API = f"https://api.telegram.org/bot{BOT_TOKEN}"


def telegram(method, data=None):
    response = requests.post(
        f"{API}/{method}",
        json=data or {},
        timeout=30
    )
    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        raise RuntimeError(str(result))

    return result.get("result")


def send_message(chat_id, text, keyboard=None):
    data = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML"
    }

    if keyboard:
        data["reply_markup"] = keyboard

    return telegram("sendMessage", data)


def answer_callback(callback_id, text=""):
    return telegram("answerCallbackQuery", {
        "callback_query_id": callback_id,
        "text": text
    })


# =====================================
# BANCO DE DADOS
# =====================================

def db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL não configurada")

    return psycopg2.connect(
        DATABASE_URL,
        sslmode=os.getenv("DB_SSLMODE", "require")
    )


def init_database():
    conn = db()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    telegram_id BIGINT NOT NULL,
                    username TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

        conn.commit()

    finally:
        conn.close()


# =====================================
# PEDIDOS
# =====================================

def create_order(user_id, username):
    conn = db()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO orders
                (telegram_id, username, status)
                VALUES (%s, %s, 'pending')
                RETURNING id
            """, (user_id, username))

            order_id = cur.fetchone()[0]

        conn.commit()
        return order_id

    finally:
        conn.close()


def get_order(order_id):
    conn = db()

    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM orders WHERE id = %s",
                (order_id,)
            )
            return cur.fetchone()

    finally:
        conn.close()


def update_order(order_id, status):
    conn = db()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE orders
                SET status = %s
                WHERE id = %s AND status = 'pending'
            """, (status, order_id))

            changed = cur.rowcount

        conn.commit()
        return changed == 1

    finally:
        conn.close()


# =====================================
# MENU PRINCIPAL
# =====================================

def main_menu():
    return {
        "inline_keyboard": [
            [
                {
                    "text": "🎮 COMPRAR PACOTE",
                    "callback_data": "buy"
                }
            ],
            [
                {
                    "text": "📦 O que está incluído?",
                    "callback_data": "details"
                }
            ],
            [
                {
                    "text": "💬 Suporte",
                    "callback_data": "support"
                }
            ]
        ]
    }


def start_user(chat_id):
    text = (
        "🎮 <b>GTA MOBILE DOWNLOADS</b>\n\n"
        "Bem-vindo!\n\n"
        "Tenha acesso ao pacote completo de arquivos "
        "e materiais de instalação.\n\n"
        "💰 <b>Pacote completo: R$ 15,00</b>\n\n"
        "Escolha uma opção abaixo:"
    )

    send_message(chat_id, text, main_menu())


# =====================================
# COMPRA
# =====================================

def new_purchase(chat_id, user):
    order_id = create_order(
        user.id,
        user.username or ""
    )

    keyboard = {
        "inline_keyboard": [
            [
                {
                    "text": "💜 PAGAR NO NUBANK",
                    "url": PAYMENT_URL
                }
            ],
            [
                {
                    "text": "✅ JÁ REALIZEI O PAGAMENTO",
                    "callback_data": f"paid:{order_id}"
                }
            ]
        ]
    }

    text = (
        f"🛒 <b>PEDIDO #{order_id}</b>\n\n"
        f"Produto: Pacote GTA Mobile\n"
        f"Valor: R$ {PRICE}\n\n"
        "1. Abra o link do Nubank.\n"
        "2. Realize o pagamento.\n"
        "3. Volte aqui e informe que pagou.\n\n"
        "⚠️ A liberação será feita somente "
        "depois da confirmação manual do administrador."
    )

    send_message(chat_id, text, keyboard)


def notify_admin(order_id):
    order = get_order(order_id)

    if not order:
        return

    username = order["username"] or "Sem username"

    keyboard = {
        "inline_keyboard": [
            [
                {
                    "text": "✅ APROVAR E ENTREGAR",
                    "callback_data": f"approve:{order_id}"
                }
            ],
            [
                {
                    "text": "❌ REJEITAR",
                    "callback_data": f"reject:{order_id}"
                }
            ]
        ]
    }

    text = (
        "🔔 <b>NOVO PAGAMENTO INFORMADO</b>\n\n"
        f"Pedido: #{order_id}\n"
        f"Cliente: @{username}\n"
        f"ID Telegram: <code>{order['telegram_id']}</code>\n"
        f"Valor: R$ {PRICE}\n\n"
        "Confira o recebimento diretamente no Nubank "
        "antes de aprovar."
    )

    send_message(ADMIN_ID, text, keyboard)


# =====================================
# ENTREGA AUTOMÁTICA
# =====================================

def deliver_files(user_id, order_id):
    for message_id, description in FILES:
        telegram("copyMessage", {
            "chat_id": user_id,
            "from_chat_id": STORAGE_CHANNEL_ID,
            "message_id": message_id
        })

        logger.info(
            "Pedido %s: enviado %s",
            order_id,
            description
        )

    send_message(
        user_id,
        f"🎉 <b>PAGAMENTO APROVADO!</b>\n\n"
        f"Pedido #{order_id}\n\n"
        "Os quatro materiais foram enviados acima.\n\n"
        "Obrigado pela compra!"
    )


# =====================================
# ADMINISTRAÇÃO
# =====================================

def handle_admin_callback(callback, action, order_id):
    user_id = callback["from"]["id"]
    callback_id = callback["id"]

    if user_id != ADMIN_ID:
        answer_callback(callback_id, "Acesso não autorizado.")
        return

    order = get_order(order_id)

    if not order:
        answer_callback(callback_id, "Pedido não encontrado.")
        return

    if order["status"] != "pending":
        answer_callback(callback_id, "Pedido já processado.")
        return

    if action == "approve":
        changed = update_order(order_id, "approved")

        if not changed:
            answer_callback(callback_id, "Pedido já processado.")
            return

        try:
            deliver_files(order["telegram_id"], order_id)

            send_message(
                ADMIN_ID,
                f"✅ Pedido #{order_id} aprovado e entregue."
            )

            answer_callback(callback_id, "Aprovado!")

        except Exception:
            logger.exception("Erro na entrega do pedido %s", order_id)

            send_message(
                ADMIN_ID,
                f"⚠️ Pedido #{order_id} aprovado, "
                "mas houve erro na entrega. Verifique os logs."
            )

            answer_callback(callback_id, "Erro na entrega.")

    elif action == "reject":
        changed = update_order(order_id, "rejected")

        if changed:
            send_message(
                order["telegram_id"],
                f"❌ O pedido #{order_id} não foi aprovado.\n\n"
                "Entre em contato com o suporte."
            )

            answer_callback(callback_id, "Pedido rejeitado.")


# =====================================
# ATUALIZAÇÕES DO TELEGRAM
# =====================================

def process_update(update):
    if "message" in update:
        message = update["message"]
        chat_id = message["chat"]["id"]
        user = message["from"]
        text = message.get("text", "")

        if text == "/start":
            start_user(chat_id)

        elif text == "/me":
            send_message(
                chat_id,
                f"Seu ID Telegram é: <code>{user['id']}</code>"
            )

        elif text == "/admin":
            if user["id"] == ADMIN_ID:
                send_message(
                    chat_id,
                    "🔐 Painel administrativo ativo.\n"
                    "Os pedidos pendentes aparecem aqui."
                )
            else:
                send_message(chat_id, "Acesso não autorizado.")

        elif text == "/cancel":
            send_message(
                chat_id,
                "Para iniciar novamente, use /start."
            )

    elif "callback_query" in update:
        callback = update["callback_query"]
        data = callback.get("data", "")
        chat_id = callback["message"]["chat"]["id"]

        if data == "buy":
            answer_callback(callback["id"])
            user = callback["from"]

            class TelegramUser:
                id = user["id"]
                username = user.get("username")

            new_purchase(chat_id, TelegramUser)

        elif data == "details":
            answer_callback(callback["id"])

            send_message(
                chat_id,
                "📦 <b>O PACOTE CONTÉM:</b>\n\n"
                "1️⃣ GTA Mobile Completo\n"
                "2️⃣ GTA Mobile Lite\n"
                "3️⃣ Arquivo extra\n"
                "4️⃣ Vídeo de instalação\n\n"
                "💰 Valor: R$ 15,00",
                main_menu()
            )

        elif data == "support":
            answer_callback(callback["id"])

            send_message(
                chat_id,
                "💬 Para suporte, entre em contato "
                "com o administrador do bot."
            )

        elif data.startswith("paid:"):
            answer_callback(
                callback["id"],
                "Aviso enviado ao administrador."
            )

            order_id = int(data.split(":")[1])
            order = get_order(order_id)

            if order and order["telegram_id"] == callback["from"]["id"]:
                if order["status"] == "pending":
                    notify_admin(order_id)
                else:
                    send_message(chat_id, "Este pedido já foi processado.")

        elif data.startswith("approve:"):
            order_id = int(data.split(":")[1])

            handle_admin_callback(
                callback,
                "approve",
                order_id
            )

        elif data.startswith("reject:"):
            order_id = int(data.split(":")[1])

            handle_admin_callback(
                callback,
                "reject",
                order_id
            )


# =====================================
# SERVIDOR RENDER
# =====================================

@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "status": "online",
        "bot": "GTA Mobile Downloads",
        "version": "1.0"
    })


@app.route("/health", methods=["GET"])
def health():
    try:
        conn = db()
        conn.close()

        return jsonify({
            "status": "healthy",
            "database": "connected"
        })

    except Exception as error:
        logger.exception("Erro no health check")

        return jsonify({
            "status": "error",
            "message": str(error)
        }), 500


@app.route("/webhook", methods=["POST"])
def webhook():
    if WEBHOOK_SECRET:
        received_secret = request.headers.get(
            "X-Telegram-Bot-Api-Secret-Token"
        )

        if received_secret != WEBHOOK_SECRET:
            return jsonify({"ok": False}), 403

    update = request.get_json(silent=True) or {}

    try:
        process_update(update)
    except Exception:
        logger.exception("Erro processando atualização")

    return jsonify({"ok": True})


# =====================================
# INICIALIZAÇÃO
# =====================================

try:
    if BOT_TOKEN and DATABASE_URL:
        init_database()
        logger.info("Banco de dados inicializado.")

        render_url = os.getenv("RENDER_EXTERNAL_URL")

        if render_url:
            webhook_data = {
                "url": render_url.rstrip("/") + "/webhook"
            }

            if WEBHOOK_SECRET:
                webhook_data["secret_token"] = WEBHOOK_SECRET

            telegram("setWebhook", webhook_data)
            logger.info("Webhook configurado.")

except Exception:
    logger.exception("Erro na inicialização")

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000"))
      )
          
