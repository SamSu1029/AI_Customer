from app.celery_app import create_celery_app
from app.config import get_settings
import logging
from celery.signals import after_setup_logger


@after_setup_logger.connect
def configure_client_logging(**kwargs):
    # HTTP客户端默认INFO会输出带签名的临时上传URL，日志只保留业务阶段。
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

celery_app = create_celery_app(get_settings())
