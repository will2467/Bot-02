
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
PAYMENT_URL = os.getenv("PAYMENT_URL", "")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")

STORAGE_CHANNEL_ID = os.getenv("STORAGE_CHANNEL_ID", "")
PUBLIC_CHANNEL_ID = os.getenv("PUBLIC_CHANNEL_ID", "@GTA5MobileDownloads")
CHANNEL_URL = os.getenv(
    "CHANNEL_URL",
    "https://t.me/GTA5MobileDownloads"
)

BOT_USERNAME = os.getenv("BOT_USERNAME", "VortexMobileBR_bot")
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "")

GTA_FULL_MESSAGE_ID = int(os.getenv("GTA_FULL_MESSAGE_ID", "7"))
GTA_LITE_MESSAGE_ID = int(os.getenv("GTA_LITE_MESSAGE_ID", "8"))
EXTRA_FILE_MESSAGE_ID = int(os.getenv("EXTRA_FILE_MESSAGE_ID", "9"))
INSTALL_VIDEO_MESSAGE_ID = int(os.getenv("INSTALL_VIDEO_MESSAGE_ID", "10"))

PRICE = 15.00

app = Flask(__name__)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("vortex")

API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"

# ==========================================
# TELEGRAM
# ==========================================

def telegram(method, data=None, files=None):
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN não configurado.")

    response = requests.post(
        f"{API_URL}/{method}",
        data=data,
        files=files,
        timeout=40
    )

    result = response.json()

    if not result.get("ok"):
        raise RuntimeError(str(result))

    return result.get("result")


def send_message(chat_id, text, reply_markup=None):
    data = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML"
    }

    if reply_markup:
        import json
        data["reply_markup"] = json.dumps(reply_markup)

    return telegram("sendMessage", data)


def answer_callback(callback_id, text=""):
    return telegram("answerCallbackQuery", {
        "callback_query_id": callback_id,
        "text": text
    })


def copy_file(chat_id, message_id):
    return telegram("copyMessage", {
        "chat_id": chat_id,
        "from_chat_id": STORAGE_CHANNEL_ID,
        "message_id": message_id
    })


# ==========================================
# BANCO DE DADOS
# ==========================================

def get_connection():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL não configurado.")

    return psycopg2.connect(
        DATABASE_URL,
        cursor_factory=RealDictCursor,
        connect_timeout=15
    )


def init_database():
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    username TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            cur.execute("""
                CREATE TABLE IF NOT EXISTS bot_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT
                )
            """)

    logger.info("Banco de dados inicializado.")


def get_setting(key):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT setting_value FROM bot_settings WHERE setting_key = %s",
                (key,)
            )
            row = cur.fetchone()
            return row["setting_value"] if row else None


def save_setting(key, value):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO bot_settings (setting_key, setting_value)
                VALUES (%s, %s)
                ON CONFLICT (setting_key)
                DO UPDATE SET setting_value = EXCLUDED.setting_value
            """, (key, str(value)))


def create_order(user_id, username):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO orders (user_id, username, status)
                VALUES (%s, %s, 'pending')
                RETURNING id
            """, (user_id, username))

            return cur.fetchone()["id"]


def get_order(order_id):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM orders WHERE id = %s",
                (order_id,)
            )
            return cur.fetchone()


def get_pending_order(user_id):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT * FROM orders
                WHERE user_id = %s
                  AND status IN ('pending', 'awaiting_proof', 'review')
                ORDER BY id DESC
                LIMIT 1
            """, (user_id,))

            return cur.fetchone()


def update_order(order_id, status):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE orders
                SET status = %s, updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
            """, (status, order_id))


# ==========================================
# CANAL
# ==========================================

def is_channel_member(user_id):
    try:
        result = telegram("getChatMember", {
            "chat_id": PUBLIC_CHANNEL_ID,
            "user_id": user_id
        })

        return result.get("status") in (
            "creator",
            "administrator",
            "member"
        ) or (
            result.get("status") == "restricted"
            and result.get("is_member", False)
        )

    except Exception as error:
        logger.error("Erro ao verificar inscrição: %s", error)
        return False


def join_keyboard():
    return {
        "inline_keyboard": [
            [{
                "text": "📢 ENTRAR NO CANAL",
                "url": CHANNEL_URL
            }],
            [{
                "text": "✅ JÁ ENTREI",
                "callback_data": "check_join"
            }]
        ]
    }


def welcome_keyboard():
    return {
        "inline_keyboard": [
            [{
                "text": "🛒 COMPRAR PACOTE",
                "url": f"https://t.me/{BOT_USERNAME}?start=buy"
            }]
        ]
    }


def publish_welcome():
    text = (
        "🎮 <b>VORTEX GAMES</b>\n\n"
        "Bem-vindo ao nosso canal!\n\n"
        "📦 Conheça nosso pacote GTA Mobile.\n"
        "💰 Valor do pacote completo: <b>R$ 15,00</b>\n\n"
        "O pacote inclui:\n"
        "🎮 GTA Mobile Completo\n"
        "📱 GTA Mobile Lite\n"
        "📁 Arquivo extra\n"
        "🎬 Vídeo de instalação\n\n"
        "👇 Toque no botão abaixo para comprar."
    )

    old_id = get_setting("welcome_message_id")

    if old_id:
        try:
            telegram("editMessageText", {
                "chat_id": PUBLIC_CHANNEL_ID,
                "message_id": int(old_id),
                "text": text,
                "parse_mode": "HTML",
                "reply_markup": __import__("json").dumps(
                    welcome_keyboard()
                )
            })

            telegram("pinChatMessage", {
                "chat_id": PUBLIC_CHANNEL_ID,
                "message_id": int(old_id),
                "disable_notification": True
            })

            return int(old_id)

        except Exception as error:
            logger.error("Não foi possível editar a mensagem antiga: %s", error)
            raise RuntimeError(
                "A mensagem antiga não pôde ser atualizada. "
                "Verifique as permissões do bot no canal antes de publicar outra."
            )

    message = send_message(
        PUBLIC_CHANNEL_ID,
        text,
        welcome_keyboard()
    )

    message_id = message["message_id"]

    telegram("pinChatMessage", {
        "chat_id": PUBLIC_CHANNEL_ID,
        "message_id": message_id,
        "disable_notification": True
    })

    save_setting("welcome_message_id", message_id)

    return message_id


# ==========================================
# MENUS
# ==========================================

def main_keyboard():
    return {
        "inline_keyboard": [
            [{
                "text": "🛒 Comprar pacote",
                "callback_data": "buy"
            }],
            [{
                "text": "📦 Meus downloads",
                "callback_data": "downloads"
            }],
            [{
                "text": "📋 Consultar pagamento",
                "callback_data": "orders"
            }],
            [{
                "text": "📞 Atendimento",
                "callback_data": "support"
            }],
            [{
                "text": "📢 Nosso canal",
                "url": CHANNEL_URL
            }]
        ]
    }


def start_user(chat_id):
    send_message(
        chat_id,
        "🎮 <b>VORTEX GAMES</b>\n\n"
        "Bem-vindo à nossa loja!\n"
        "Escolha uma opção abaixo:",
        main_keyboard()
    )


def require_membership(chat_id, user_id):
    if not is_channel_member(user_id):
        send_message(
            chat_id,
            "📢 Para comprar, primeiro entre no nosso canal.\n\n"
            "Depois toque em JÁ ENTREI.",
            join_keyboard()
        )
        return False

    return True


# ==========================================
# COMPRA
# ==========================================

def show_product(chat_id, user_id, username):
    if not require_membership(chat_id, user_id):
        return

    order_id = create_order(user_id, username)

    keyboard = {
        "inline_keyboard": [
            [{
                "text": "💳 PAGAR PELO NUBANK",
                "url": PAYMENT_URL
            }],
            [{
                "text": "✅ JÁ PAGUEI",
                "callback_data": f"paid:{order_id}"
            }],
            [{
                "text": "⬅️ Voltar",
                "callback_data": "menu"
            }]
        ]
    }

    send_message(
        chat_id,
        "🎮 <b>GTA MOBILE - PACOTE COMPLETO</b>\n\n"
        "Você receberá os 4 materiais:\n\n"
        "1️⃣ GTA Mobile Completo\n"
        "2️⃣ GTA Mobile Lite\n"
        "3️⃣ Arquivo extra\n"
        "4️⃣ Vídeo de instalação\n\n"
        "💰 <b>Valor único: R$ 15,00</b>\n\n"
        "Clique no botão abaixo para realizar o pagamento. "
        "Depois, toque em JÁ PAGUEI e envie o comprovante.",
        keyboard
    )


def request_proof(chat_id, order_id):
    update_order(order_id, "awaiting_proof")

    send_message(
        chat_id,
        "📸 Agora envie aqui a foto do comprovante do pagamento.\n\n"
        "Aguarde a conferência do administrador."
    )


# ==========================================
# COMPROVANTE
# ==========================================

def receive_proof(message):
    user = message.get("from", {})
    user_id = user.get("id")
    chat_id = message["chat"]["id"]

    if not message.get("photo"):
        return

    order = get_pending_order(user_id)

    if not order:
        send_message(
            chat_id,
            "Você não possui uma compra pendente. "
            "Use /start para abrir o menu."
        )
        return

    update_order(order["id"], "review")

    photo_id = message["photo"][-1]["file_id"]

    caption = (
        "🧾 <b>COMPROVANTE RECEBIDO</b>\n\n"
        f"Pedido: #{order['id']}\n"
        f"Cliente: {user.get('first_name', 'Cliente')}\n"
        f"ID: <code>{user_id}</code>\n"
        f"Valor: R$ {PRICE:.2f}\n\n"
        "Confira o pagamento no Nubank antes de aprovar."
    )

    keyboard = {
        "inline_keyboard": [
            [{
                "text": "✅ APROVAR",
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
        "photo": photo_id,
        "caption": caption,
        "parse_mode": "HTML",
        "reply_markup": __import__("json").dumps(keyboard)
    })

    send_message(
        chat_id,
        "✅ Comprovante enviado para análise.\n\n"
        "Você receberá uma mensagem quando a conferência terminar."
    )


# ==========================================
# ENTREGA
# ==========================================

def deliver_order(order):
    user_id = order["user_id"]

    try:
        copy_file(user_id, GTA_FULL_MESSAGE_ID)
        copy_file(user_id, GTA_LITE_MESSAGE_ID)
        copy_file(user_id, EXTRA_FILE_MESSAGE_ID)
        copy_file(user_id, INSTALL_VIDEO_MESSAGE_ID)

        update_order(order["id"], "approved")

        send_message(
            user_id,
            "🎉 <b>COMPRA APROVADA!</b>\n\n"
            "Seus 4 materiais foram enviados acima.\n\n"
            "Obrigado por comprar na VORTEX GAMES! ❤️"
        )

    except Exception as error:
        logger.exception("Erro na entrega do pedido: %s", error)

        send_message(
            ADMIN_ID,
            f"⚠️ Erro na entrega do pedido #{order['id']}:\n{error}"
        )


# ==========================================
# BOTÕES
# ==========================================

def process_callback(callback):
    data = callback.get("data", "")
    user = callback.get("from", {})
    user_id = user.get("id")
    chat_id = callback.get("message", {}).get("chat", {}).get("id")
    callback_id = callback["id"]

    if data == "menu":
        answer_callback(callback_id)
        start_user(chat_id)
        return

    if data == "buy":
        answer_callback(callback_id)
        show_product(
            chat_id,
            user_id,
            user.get("username", "")
        )
        return

    if data == "check_join":
        answer_callback(callback_id)

        if is_channel_member(user_id):
            send_message(
                chat_id,
                "✅ Inscrição confirmada!"
            )
            start_user(chat_id)
        else:
            send_message(
                chat_id,
                "❌ Ainda não consegui confirmar sua inscrição. "
                "Entre no canal e tente novamente.",
                join_keyboard()
            )
        return

    if data.startswith("paid:"):
        answer_callback(callback_id)

        try:
            order_id = int(data.split(":")[1])
            order = get_order(order_id)

            if not order or order["user_id"] != user_id:
                send_message(chat_id, "Pedido não encontrado.")
                return

            if order["status"] not in ("pending", "awaiting_proof"):
                send_message(
                    chat_id,
                    "Esse pedido já está em análise ou foi finalizado."
                )
                return

            request_proof(chat_id, order_id)

        except Exception:
            logger.exception("Erro ao processar pagamento informado.")
            send_message(chat_id, "Não consegui localizar seu pedido.")

        return

    if data == "downloads":
        answer_callback(callback_id)

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT id, status FROM orders
                    WHERE user_id = %s
                    ORDER BY id DESC
                    LIMIT 5
                """, (user_id,))
                orders = cur.fetchall()

        approved = [
            item for item in orders
            if item["status"] == "approved"
        ]

        if approved:
            send_message(
                chat_id,
                "📦 Você possui compra aprovada.\n"
                "Se precisar receber novamente os materiais, "
                "entre em contato com o atendimento."
            )
        else:
            send_message(
                chat_id,
                "Você ainda não possui downloads liberados."
            )
        return

    if data == "orders":
        answer_callback(callback_id)

        order = get_pending_order(user_id)

        if order:
            send_message(
                chat_id,
                f"📋 Seu pedido #{order['id']} está com status: "
                f"<b>{order['status']}</b>."
            )
        else:
            send_message(
                chat_id,
                "Não encontrei pedidos pendentes para você."
            )
        return

    if data == "support":
        answer_callback(callback_id)

        if ADMIN_USERNAME:
            send_message(
                chat_id,
                f"📞 Atendimento: https://t.me/{ADMIN_USERNAME}"
            )
        else:
            send_message(
                chat_id,
                "📞 Para atendimento, envie uma mensagem ao administrador."
            )
        return

    if data.startswith("approve:") or data.startswith("reject:"):
        if user_id != ADMIN_ID:
            answer_callback(callback_id, "Apenas o administrador pode fazer isso.")
            return

        try:
            order_id = int(data.split(":")[1])
            order = get_order(order_id)

            if not order:
                answer_callback(callback_id, "Pedido não encontrado.")
                return

            if order["status"] != "review":
                answer_callback(callback_id, "Esse pedido já foi processado.")
                return

            if data.startswith("approve:"):
                answer_callback(callback_id, "Pedido aprovado.")
                deliver_order(order)

                telegram("editMessageCaption", {
                    "chat_id": chat_id,
                    "message_id": callback["message"]["message_id"],
                    "caption": f"✅ Pedido #{order_id} aprovado e processado."
                })

            else:
                update_order(order_id, "rejected")
                answer_callback(callback_id, "Pedido rejeitado.")

                send_message(
                    order["user_id"],
                    "❌ Seu comprovante foi rejeitado.\n\n"
                    "Entre em contato com o atendimento se precisar de ajuda."
                )

                telegram("editMessageCaption", {
                    "chat_id": chat_id,
                    "message_id": callback["message"]["message_id"],
                    "caption": f"❌ Pedido #{order_id} rejeitado."
                })

        except Exception:
            logger.exception("Erro ao processar decisão do administrador.")
            answer_callback(callback_id, "Ocorreu um erro.")

        return

    answer_callback(callback_id)


# ==========================================
# ATUALIZAÇÕES DO TELEGRAM
# ==========================================

def process_update(update):
    if "callback_query" in update:
        process_callback(update["callback_query"])
        return

    if "message" not in update:
        return

    message = update["message"]
    chat_id = message["chat"]["id"]
    user = message.get("from", {})
    user_id = user.get("id")
    text = message.get("text", "")

    if message.get("photo"):
        receive_proof(message)
        return

    if text.startswith("/start"):
        parts = text.split(maxsplit=1)

        if len(parts) > 1 and parts[1] == "buy":
            show_product(
                chat_id,
                user_id,
                user.get("username", "")
            )
        else:
            start_user(chat_id)
        return

    if text == "/publicar_boas_vindas":
        if user_id != ADMIN_ID:
            send_message(chat_id, "Você não tem autorização.")
            return

        try:
         init_database()
    configure_webhook()
except Exception:
    logger.exception("Falha na inicialização. Verifique as variáveis do Render.")

