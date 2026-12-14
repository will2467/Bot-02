
import os
import logging
import threading
import requests
import psycopg2

from flask import Flask, request, jsonify
from psycopg2.extras import RealDictCursor

# ==========================================
# CONFIGURAÇÕES
# ==========================================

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
    ("GTA Mobile Completo", "GTA_FULL_MESSAGE_ID"),
    ("GTA Mobile Lite", "GTA_LITE_MESSAGE_ID"),
    ("Arquivo extra", "EXTRA_FILE_MESSAGE_ID"),
    ("Vídeo de instalação", "INSTALL_VIDEO_MESSAGE_ID"),
]

app = Flask(__name__)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("vortex")

API = f"https://api.telegram.org/bot{BOT_TOKEN}"

# ==========================================
# TELEGRAM
# ==========================================

def telegram(method, data=None):
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN não configurado")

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


# ==========================================
# BANCO DE DADOS
# ==========================================

def db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL não configurada")

    return psycopg2.connect(
        DATABASE_URL,
        sslmode=os.getenv("DB_SSLMODE", "require"),
        connect_timeout=10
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
                    proof_file_id TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS
                idx_orders_telegram_status
                ON orders (telegram_id, status)
            """)

        conn.commit()
    finally:
        conn.close()


# ==========================================
# PEDIDOS
# ==========================================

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


def set_proof(order_id, user_id, file_id):
    conn = db()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE orders
                SET status = 'review',
                    proof_file_id = %s
                WHERE id = %s
                  AND telegram_id = %s
                  AND status = 'pending'
            """, (file_id, order_id, user_id))

            changed = cur.rowcount

        conn.commit()
        return changed == 1
    finally:
        conn.close()


def get_pending_order(user_id):
    conn = db()

    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT * FROM orders
                WHERE telegram_id = %s
                  AND status = 'pending'
                ORDER BY id DESC
                LIMIT 1
            """, (user_id,))

            return cur.fetchone()
    finally:
        conn.close()


def change_status(order_id, old_status, new_status):
    conn = db()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE orders
                SET status = %s
                WHERE id = %s AND status = %s
            """, (new_status, order_id, old_status))

            changed = cur.rowcount

        conn.commit()
        return changed == 1
    finally:
        conn.close()


def user_orders(user_id):
    conn = db()

    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT id, status, created_at
                FROM orders
                WHERE telegram_id = %s
                ORDER BY id DESC
                LIMIT 10
            """, (user_id,))

            return cur.fetchall()
    finally:
        conn.close()


# ==========================================
# MENU
# ==========================================

def main_menu():
    return {
        "inline_keyboard": [
            [{"text": "🎮 COMPRAR PACOTE",
              "callback_data": "buy"}],
            [{"text": "📦 CONTEÚDO DO PACOTE",
              "callback_data": "details"}],
            [{"text": "📋 MEUS PEDIDOS",
              "callback_data": "orders"}],
            [{"text": "💬 ATENDIMENTO",
              "callback_data": "support"}],
            [{"text": "📢 NOSSO CANAL",
              "url": os.getenv(
                  "CHANNEL_URL",
                  "https://t.me/GTA5MobileDownloads"
              )}]
        ]
    }


def start_user(chat_id):
    text = (
        "🎮 <b>VORTEX GAMES</b>\n\n"
        "Bem-vindo à nossa loja!\n\n"
        "Adquira o pacote GTA Mobile completo "
        "com os materiais de instalação.\n\n"
        "💰 <b>Valor: R$ 15,00</b>\n\n"
        "Escolha uma opção:"
    )

    send_message(chat_id, text, main_menu())


# ==========================================
# COMPRA
# ==========================================

def new_purchase(chat_id, user):
    order_id = create_order(
        user.id,
        user.username or ""
    )

    keyboard = {
        "inline_keyboard": [
            [{
                "text": "💜 PAGAR PELO NUBANK",
                "url": PAYMENT_URL
            }],
            [{
                "text": "✅ JÁ PAGUEI",
                "callback_data": f"paid:{order_id}"
            }]
        ]
    }

    text = (
        f"🛒 <b>PEDIDO #{order_id}</b>\n\n"
        "Produto: Pacote GTA Mobile\n"
        f"Valor: R$ {PRICE}\n\n"
        "1. Abra o link do Nubank.\n"
        "2. Faça o pagamento.\n"
        "3. Volte ao bot e aperte JÁ PAGUEI.\n"
        "4. Envie uma foto do comprovante.\n\n"
        "⚠️ A entrega depende da conferência "
        "do pagamento pelo administrador."
    )

    send_message(chat_id, text, keyboard)


def notify_admin(order, file_id):
    username = order["username"] or "Sem username"

    keyboard = {
        "inline_keyboard": [
            [{
                "text": "✅ APROVAR E ENTREGAR",
                "callback_data": f"approve:{order['id']}"
            }],
            [{
                "text": "❌ REJEITAR",
                "callback_data": f"reject:{order['id']}"
            }]
        ]
    }

    telegram("sendPhoto", {
        "chat_id": ADMIN_ID,
        "photo": file_id,
        "caption": (
            f"🔔 <b>COMPROVANTE RECEBIDO</b>\n\n"
            f"Pedido: #{order['id']}\n"
            f"Cliente: @{username}\n"
            f"ID: <code>{order['telegram_id']}</code>\n"
            f"Valor: R$ {PRICE}\n\n"
            "Confira o recebimento no Nubank."
        ),
        "parse_mode": "HTML",
        "reply_markup": keyboard
    })


# ==========================================
# ENTREGA
# ==========================================

def deliver_files(user_id, order_id):
    for description, env_name in FILES:
        raw_id = os.getenv(env_name, "")

        if not raw_id:
            raise RuntimeError(
                f"Variável {env_name} não configurada"
            )

        message_id = int(raw_id)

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
        "Os quatro materiais foram enviados.\n\n"
        "Obrigado por comprar na VORTEX GAMES!"
    )


# ==========================================
# ADMINISTRAÇÃO
# ==========================================

def handle_admin(callback, action, order_id):
    admin_id = callback["from"]["id"]
    callback_id = callback["id"]

    if admin_id != ADMIN_ID:
        answer_callback(callback_id, "Acesso não autorizado.")
        return

    order = get_order(order_id)

    if not order:
        answer_callback(callback_id, "Pedido não encontrado.")
        return

    if action == "approve":
        if order["status"] != "review":
            answer_callback(callback_id, "Pedido não está em revisão.")
            return

        if not change_status(order_id, "review", "delivering"):
            answer_callback(callback_id, "Pedido já processado.")
            return

        answer_callback(callback_id, "Aprovando entrega...")

        try:
            deliver_files(order["telegram_id"], order_id)

            change_status(order_id, "delivering", "delivered")

            send_message(
                ADMIN_ID,
                f"✅ Pedido #{order_id} entregue com sucesso."
            )

        except Exception:
            logger.exception("Falha na entrega do pedido %s", order_id)

            change_status(order_id, "delivering", "review")

            send_message(
                ADMIN_ID,
                f"⚠️ Erro na entrega do pedido #{order_id}. "
                "O pedido voltou para revisão. Verifique os logs."
            )

    elif action == "reject":
        if change_status(order_id, "review", "rejected"):
            send_message(
                order["telegram_id"],
                f"❌ O pedido #{order_id} não foi aprovado.\n\n"
                "Entre em contato com o suporte."
            )
            answer_callback(callback_id, "Pedido rejeitado.")
        else:
            answer_callback(callback_id, "Pedido já processado.")


# ==========================================
# PROCESSAMENTO DE MENSAGENS
# ==========================================

def process_update(update):
    if "message" in update:
        message = update["message"]
        chat_id = message["chat"]["id"]
        user = message["from"]
        text = message.get("text", "")

        if text == "/start":
            start_user(chat_id)
            return

        if text == "/me":
            send_message(
                chat_id,
                f"Seu ID é <code>{user['id']}</code>"
            )
            return

        if text == "/admin":
            if user["id"] == ADMIN_ID:
                send_message(
                    chat_id,
                    "🔐 Painel administrativo ativo."
                )
            else:
                send_message(chat_id, "Acesso não autorizado.")
            return

        if "photo" in message:
            order = get_pending_order(user["id"])

            if not order:
                send_message(
                    chat_id,
                    "Não encontrei pedido aguardando comprovante."
                )
                return

            file_id = message["photo"][-1]["file_id"]

            if set_proof(order["id"], user["id"], file_id):
                order["status"] = "review"

                notify_admin(order, file_id)

                send_message(
                    chat_id,
                    "📨 Comprovante enviado para análise!\n\n"
                    "Aguarde a conferência do administrador."
                )
            else:
                send_message(chat_id, "Não foi possível registrar o comprovante.")
            return

        if text and text.startswith("/"):
            send_message(
                chat_id,
                "Use /start para abrir o menu."
            )


# ==========================================
# CALLBACKS
# ==========================================

def process_callback(callback):
    data = callback.get("data", "")
    chat_id = callback["message"]["chat"]["id"]
    user = callback["from"]

    if data == "buy":
        answer_callback(callback["id"])

        class TelegramUser:
            id = user["id"]
            username = user.get("username")

        new_purchase(chat_id, TelegramUser)
        return

    if data == "details":
        answer_callback(callback["id"])

        send_message(
            chat_id,
            "📦 <b>PACOTE VORTEX GAMES</b>\n\n"
            "1. GTA Mobile Completo\n"
            "2. GTA Mobile Lite\n"
            "3. Arquivo extra\n"
            "4. Vídeo de instalação\n\n"
            "💰 Valor total: R$ 15,00",
            main_menu()
        )
        return

    if data == "orders":
        answer_callback(callback["id"])

        orders = user_orders(user["id"])

        if not orders:
            send_message(chat_id, "Você ainda não tem pedidos.")
            return

        lines = ["📋 <b>SEUS PEDIDOS</b>\n"]

        for order in orders:
            lines.append(
                f"Pedido #{order['id']} — {order['status']}"
            )

        send_message(chat_id, "\n".join(lines), main_menu())
        return

    if data == "support":
        answer_callback(callback["id"])

        send_message(
            chat_id,
            "💬 Para atendimento, entre em contato "
            "com o administrador da VORTEX GAMES."
        )
        return

    if data.startswith("paid:"):
        answer_callback(callback["id"])

        try:
            order_id = int(data.split(":")[1])
        except (ValueError, IndexError):
            send_message(chat_id, "Pedido inválido.")
            return

        order = get_order(order_id)

        if not order or order["telegram_id"] != user["id"]:
            send_message(chat_id, "Pedido não encontrado.")
            return

        if order["status"] != "pending":
            send_message(chat_id, "Este pedido já foi processado.")
            return

        send_message(
            chat_id,
            f"📸 Envie agora uma foto do comprovante "
            f"do pedido #{order_id}."
        )
        return

    if data.startswith("approve:") or data.startswith("reject:"):
        action, raw_id = data.split(":", 1)

        try:
            order_id = int(raw_id)
        except ValueError:
            answer_callback(callback["id"], "Pedido inválido.")
            return

        handle_admin(callback, action, order_id)
        return

    answer_callback(callback["id"], "Opção desconhecida.")


# ==========================================
# WEBHOOK TELEGRAM
# ==========================================

@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "status": "online",
        "bot": "VORTEX GAMES",
        "version": "2.0"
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
    except Exception:
        logger.exception("Erro no banco")
        return jsonify({
            "status": "error",
            "database": "disconnected"
        }), 500


@app.route("/webhook", methods=["POST"])
def webhook():
    if WEBHOOK_SECRET:
        received = request.headers.get(
            "X-Telegram-Bot-Api-Secret-Token", ""
        )

        if received != WEBHOOK_SECRET:
            return jsonify({"ok": False}), 403

    update = request.get_json(silent=True) or {}

    try:
        if "callback_query" in update:
            process_callback(update["callback_query"])
        elif "message" in update:
            process_update(update)

    except Exception:
        logger.exception("Erro ao processar atualização")

    return jsonify({"ok": True})


# ==========================================
# INICIALIZAÇÃO
# ==========================================

try:
    if BOT_TOKEN and DATABASE_URL:
        init_database()
        logger.info("Banco de dados inicializado.")

        render_url = os.getenv("RENDER_EXTERNAL_URL", "")

        if render_url:
            webhook_data = {
                "url": render_url.rstrip("/") + "/webhook"
            }

            if WEBHOOK_SECRET:
                webhook_data["secret_token"] = WEBHOOK_SECRET

            telegram("setWebhook", webhook_data)
            logger.info("Webhook configurado.")

    else:
        logger.warning(
            "Configure BOT_TOKEN e DATABASE_URL no Render."
        )

except Exception:
    logger.exception("Erro na inicialização")


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000"))
            )
    
