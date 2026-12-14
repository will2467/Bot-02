
import os
import logging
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

STORAGE_CHANNEL_ID = int(
    os.getenv("STORAGE_CHANNEL_ID", "-1005703342961")
)

PUBLIC_CHANNEL_ID = os.getenv(
    "PUBLIC_CHANNEL_ID",
    "@GTA5MobileDownloads"
)

CHANNEL_URL = os.getenv(
    "CHANNEL_URL",
    "https://t.me/GTA5MobileDownloads"
)

BOT_USERNAME = os.getenv(
    "BOT_USERNAME",
    "VortexMobileBR_bot"
).lstrip("@")

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "").lstrip("@")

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

            cur.execute("""
                CREATE TABLE IF NOT EXISTS bot_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL
                )
            """)

        conn.commit()
    finally:
        conn.close()


def get_setting(key):
    init_database()
    conn = db()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT setting_value
                FROM bot_settings
                WHERE setting_key = %s
            """, (key,))

            row = cur.fetchone()
            return row[0] if row else None
    finally:
        conn.close()


def save_setting(key, value):
    init_database()
    conn = db()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO bot_settings
                (setting_key, setting_value)
                VALUES (%s, %s)
                ON CONFLICT (setting_key)
                DO UPDATE SET setting_value = EXCLUDED.setting_value
            """, (key, str(value)))

        conn.commit()
    finally:
        conn.close()


# ==========================================
# PEDIDOS
# ==========================================

def create_order(user_id, username):
    init_database()
    conn = db()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO orders
                (telegram_id, username, status)
                VALUES (%s, %s, 'pending')
                RETURNING id
            """, (user_id, username or ""))

            order_id = cur.fetchone()[0]

        conn.commit()
        return order_id
    finally:
        conn.close()


def get_order(order_id):
    init_database()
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
    init_database()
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
    init_database()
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
    init_database()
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
    init_database()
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
# VERIFICAÇÃO DE INSCRIÇÃO NO CANAL
# ==========================================

def is_channel_member(user_id):
    result = telegram("getChatMember", {
        "chat_id": PUBLIC_CHANNEL_ID,
        "user_id": user_id
    })

    status = result.get("status")

    if status in ("creator", "administrator", "member"):
        return True

    if status == "restricted":
        return result.get("is_member", False)

    return False


def membership_message(chat_id):
    keyboard = {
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

    send_message(
        chat_id,
        "🔒 <b>ENTRE NO CANAL PARA CONTINUAR</b>\n\n"
        "Para comprar o pacote VORTEX GAMES, "
        "primeiro entre no nosso canal oficial.\n\n"
        "Depois volte aqui e aperte <b>JÁ ENTREI</b>.",
        keyboard
    )


def check_access(chat_id, user_id):
    try:
        if is_channel_member(user_id):
            return True

        membership_message(chat_id)
        return False

    except Exception:
        logger.exception("Erro ao verificar inscrição no canal")

        send_message(
            chat_id,
            "⚠️ Não consegui verificar sua inscrição agora. "
            "Tente novamente em alguns instantes."
        )
        return False


# ==========================================
# MENSAGEM FIXA DO CANAL
# ==========================================

def welcome_text():
    return (
        "🎮 <b>BEM-VINDO À VORTEX GAMES!</b>\n\n"
        "Aqui você encontra informações e novidades "
        "sobre o GTA Mobile.\n\n"
        "🚀 <b>CONHEÇA NOSSO PACOTE:</b>\n\n"
        "📦 GTA Mobile Completo\n"
        "📦 GTA Mobile Lite\n"
        "📁 Arquivo extra\n"
        "🎬 Vídeo de instalação\n\n"
        "💰 <b>TUDO POR APENAS R$ 15,00!</b>\n\n"
        "Para conhecer o pacote e realizar sua compra, "
        "aperte o botão abaixo.\n\n"
        "🔥 <b>VORTEX GAMES — SEU PACOTE GTA MOBILE!</b>"
    )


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
    old_message_id = get_setting("welcome_message_id")

    if old_message_id:
        try:
            telegram("editMessageText", {
                "chat_id": PUBLIC_CHANNEL_ID,
                "message_id": int(old_message_id),
                "text": welcome_text(),
                "parse_mode": "HTML",
                "reply_markup": welcome_keyboard()
            })

            telegram("pinChatMessage", {
                "chat_id": PUBLIC_CHANNEL_ID,
                "message_id": int(old_message_id),
                "disable_notification": True
            })

            return int(old_message_id)

        except Exception:
            logger.exception(
                "Não foi possível atualizar a mensagem antiga. "
                "Será criada uma nova."
            )

    message = send_message(
        PUBLIC_CHANNEL_ID,
        welcome_text(),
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
# MENU
# ==========================================

def main_menu():
    return {
        "inline_keyboard": [
            [{
                "text": "🎮 COMPRAR PACOTE",
                "callback_data": "buy"
            }],
            [{
                "text": "📦 CONTEÚDO DO PACOTE",
                "callback_data": "details"
            }],
            [{
                "text": "📋 MEUS PEDIDOS",
                "callback_data": "orders"
            }],
            [{
                "text": "💬 ATENDIMENTO",
                "callback_data": "support"
            }],
            [{
                "text": "📢 NOSSO CANAL",
                "url": CHANNEL_URL
            }]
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

def new_purchase(chat_id, user_id, username):
    if not PAYMENT_URL:
        send_message(
            chat_id,
            "⚠️ O link de pagamento ainda não está configurado."
        )
        return

    order_id = create_order(user_id, username or "")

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
            "🔔 <b>COMPROVANTE RECEBIDO</b>\n\n"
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
# ENTREGA DOS ARQUIVOS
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
            answer_callback(
                callback_id,
                "Pedido não está em revisão."
            )
            return

        if not change_status(order_id, "review", "delivering"):
            answer_callback(callback_id, "Pedido já processado.")
            return

        answer_callback(callback_id, "Iniciando entrega...")

        try:
            deliver_files(order["telegram_id"], order_id)

            change_status(
                order_id,
                "delivering",
                "delivered"
            )

            send_message(
                ADMIN_ID,
                f"✅ Pedido #{order_id} entregue com sucesso."
            )

        except Exception:
            logger.exception(
                "Falha na entrega do pedido %s",
                order_id
            )

            send_message(
                ADMIN_ID,
                f"⚠️ Falha durante a entrega do pedido #{order_id}. "
                "Confira os logs e os arquivos enviados antes "
                "de tentar qualquer reenvio."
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
    if "message" not in update:
        return

    message = update["message"]
    chat_id = message["chat"]["id"]
    user = message.get("from", {})
    user_id = user.get("id")
    text = message.get("text", "")

    if not user_id:
        return

    if text.startswith("/start"):
        parts = text.split(maxsplit=1)

        if len(parts) > 1 and parts[1] == "buy":
            if check_access(chat_id, user_id):
                new_purchase(
                    chat_id,
                    user_id,
                    user.get("username")
                )
            return

        start_user(chat_id)
        return

    if text == "/me":
        send_message(
            chat_id,
            f"Seu ID é <code>{user_id}</code>"
        )
        return

    if text == "/admin":
        if user_id == ADMIN_ID:
            send_message(
                chat_id,
                "🔐 Painel administrativo ativo.\n\n"
                "Use /publicar_boas_vindas para publicar "
                "ou atualizar a mensagem fixa do canal."
            )
        else:
            send_message(chat_id, "Acesso não autorizado.")
        return

    if text == "/publicar_boas_vindas":
        if user_id != ADMIN_ID:
            send_message(chat_id, "Acesso não autorizado.")
            return

        try:
            message_id = publish_welcome()

            send_message(
                chat_id,
                "✅ Mensagem de boas-vindas publicada e fixada "
                "no canal!\n\n"
                f"ID da mensagem: {message_id}"
            )
        except Exception:
            logger.exception("Erro ao publicar boas-vindas")

            send_message(
                chat_id,
                "❌ Não consegui publicar a mensagem. "
                "Confira os logs do Render."
            )
        return

    if "photo" in message:
        order = get_pending_order(user_id)

        if not order:
            send_message(
                chat_id,
                "Não encontrei pedido aguardando comprovante."
            )
            return

        file_id = message["photo"][-1]["file_id"]

        if set_proof(order["id"], user_id, file_id):
            order["status"] = "review"

            try:
                notify_admin(order, file_id)
            except Exception:
                logger.exception("Não foi possível notificar o administrador")
                send_message(
                    chat_id,
                    "⚠️ O comprovante foi registrado, mas não consegui "
                    "avisar o administrador. Tente novamente mais tarde."
                )
                return

            send_message(
                chat_id,
                "📨 Comprovante enviado para análise!\n\n"
                "Aguarde a conferência do administrador."
            )
        else:
            send_message(
                chat_id,
                "Não foi possível registrar o comprovante."
            )
        return

    if text and text.startswith("/"):
        send_message(
            chat_id,
            "Use /start para abrir o menu."
        )


# ==========================================
# CALLBACKS DOS BOTÕES
# ==========================================


