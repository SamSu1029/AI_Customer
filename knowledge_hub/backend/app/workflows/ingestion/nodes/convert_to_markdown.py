"""将 PDF、DOCX、TXT 文档统一转换为 Markdown。

PDF 使用 MinerU 云端接口解析，DOCX 使用 Mammoth 和 markdownify 在本地转换。
无论输入是哪种格式，本节点最终都向后续节点提供统一的 markdown_path。
"""

from datetime import datetime
import logging
from pathlib import Path
import shutil
import time
from typing import Any
import zipfile

import mammoth
from markdownify import markdownify
import httpx


from app.config import Settings, get_settings
from app.errors import ExternalServiceError, ValidationBusinessError
from app.workflows.ingestion.base import NodeBase
from app.workflows.ingestion.state import IngestionState
from app.workflows.ingestion.plain_text import decode_text, text_to_markdown


logger = logging.getLogger(__name__)


class ConvertToMarkdown(NodeBase):
    """根据文档类型执行转换，并返回生成的 Markdown 文件路径。"""

    name = "convert_to_markdown"

    def __init__(self, settings: Settings | None = None, batch_id=None, checkpoint=None):
        super().__init__()
        self.settings = settings
        self.batch_id = batch_id
        self.checkpoint = checkpoint

    def upload_pdf_to_mineru(self, local_file_path_obj):
        """申请上传地址，上传 PDF，返回 batch_id。"""
        # 1. 从配置中读取 MinerU 地址和访问令牌。
        settings = self.settings or get_settings()
        token = settings.mineru_token.get_secret_value()
        base_url = str(settings.mineru_base_url).rstrip("/")
        url = f"{base_url}/file-urls/batch"
        header = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        }
        # 2. 告诉 MinerU 本次要处理哪些文件，并申请对应的上传地址。
        # MinerU 的批量接口要求 files 是列表；当前节点一次只处理一个 PDF。
        data = {
            "files": [
                {
                    "name": f"{local_file_path_obj.name}",
                    "data_id": local_file_path_obj.stem,
                }
            ],
            "model_version": "vlm",
        }
        file_path = [str(local_file_path_obj)]

        # 3. 调用批量上传地址接口。网络连接失败时转换为项目统一异常。
        try:
            response = httpx.post(
                url,
                headers=header,
                json=data,
                timeout=30,
            )
        except httpx.RequestError as error:
            raise ExternalServiceError(
                "连接 MinerU 失败，无法申请 PDF 上传地址"
            ) from error

        if response.status_code != 200:
            raise ExternalServiceError(
                f"申请 MinerU 上传地址失败，HTTP状态码：{response.status_code}"
            )
        logger.info("上传pdf文件请求成功")
        result = response.json()

        # 4. HTTP 请求成功不代表 MinerU 业务处理成功，还需要检查响应里的 code。
        if result["code"] != 0:
            raise ExternalServiceError("上传pdf文件请求数据失败")
        logger.info("上传pdf文件请求数据成功")
        batch_id = result["data"]["batch_id"]
        urls = result["data"]["file_urls"]

        if len(urls) != len(file_path):
            raise ExternalServiceError("MinerU 返回的上传地址数量与文件数量不一致")

        # 5. 将本地 PDF 上传到 MinerU 返回的临时地址。
        # 这里上传的是文件二进制内容，不需要再携带 MinerU 的 Authorization。
        for i in range(0, len(urls)):
            try:
                with open(file_path[i], "rb") as f:
                    res_upload = httpx.put(
                        urls[i],
                        content=f,
                        timeout=60,
                    )
            except httpx.RequestError as error:
                raise ExternalServiceError(
                    f"连接 MinerU 失败，无法上传 PDF：{local_file_path_obj.name}"
                ) from error

            if res_upload.status_code == 200:
                logger.info(
                    f"PDF 上传至 MinerU 成功，文件名：{local_file_path_obj.name}"
                )
            else:
                raise ExternalServiceError(
                    f"PDF 上传至 MinerU 失败，"
                    f"文件名：{local_file_path_obj.name}，"
                    f"HTTP状态码：{res_upload.status_code}"
                )
        return batch_id

    def wait_for_mineru_result(self, batch_id: str) -> str:
        """轮询解析状态，完成后返回 ZIP 下载地址。"""
        # MinerU 的 PDF 解析是异步任务，需要使用 batch_id 查询处理进度。
        settings = self.settings or get_settings()
        token = settings.mineru_token.get_secret_value()
        base_url = str(settings.mineru_base_url).rstrip("/")
        url = f"{base_url}/extract-results/batch/{batch_id}"
        headers = {"Authorization": f"Bearer {token}"}

        # 最多等待 300 秒。monotonic() 不受系统时间被手动修改的影响。
        deadline = time.monotonic() + 300
        previous_state = None
        while True:
            if time.monotonic() >= deadline:
                raise ExternalServiceError("等待 MinerU 解析 PDF 超时")

            # 查询当前批次的解析结果。
            try:
                response = httpx.get(url, headers=headers, timeout=30)
            except httpx.RequestError as error:
                raise ExternalServiceError("查询 MinerU 解析结果失败") from error

            if response.status_code != 200:
                raise ExternalServiceError(
                    f"查询 MinerU 解析结果失败，HTTP 状态码：{response.status_code}"
                )
            result = response.json()
            if result["code"] != 0:
                raise ExternalServiceError("MinerU 查询解析结果返回失败")

            # 当前一次只上传一个 PDF，因此读取第一条解析结果。
            item = result["data"]["extract_result"][0]
            state = item["state"]

            # done 表示解析完成，此时 MinerU 会提供结果 ZIP 的下载地址。
            if state == "done":
                full_zip_url = item.get("full_zip_url")
                if not full_zip_url:
                    raise ExternalServiceError("MinerU 已完成解析，但未返回 ZIP 地址")
                logger.info(f"MinerU PDF 解析完成，batch_id：{batch_id}")
                return full_zip_url
            # failed 表示解析任务已经失败，不再继续轮询。
            if state == "failed":
                raise ExternalServiceError(
                    f"MinerU 解析 PDF 失败：{item.get('err_msg') or '未知原因'}",
                    code="MINERU_PARSE_FAILED",
                )
            # 只允许预期内的处理中状态，避免未知状态造成无限等待。
            if state not in {"waiting-file", "pending", "running", "converting"}:
                raise ExternalServiceError(f"MinerU 返回未知解析状态：{state}")

            # 状态发生变化时才记录日志，避免每三秒打印完全相同的内容。
            if state != previous_state:
                logger.info(f"MinerU PDF 解析状态：{state}")
                previous_state = state

            # 每三秒查询一次，避免过于频繁地请求 MinerU。
            time.sleep(3)

    @staticmethod
    def download_zip(full_zip_url, task_dir_obj, local_file_path_obj):
        """下载 MinerU 返回的 ZIP 文件，返回 ZIP 路径。"""
        # 1. 下载 MinerU 生成的完整解析结果压缩包。
        try:
            md_zip_res = httpx.get(full_zip_url, timeout=60)
        except httpx.RequestError as error:
            raise ExternalServiceError("下载 MinerU 解析压缩包结果失败") from error
        if md_zip_res.status_code != 200:
            raise ExternalServiceError("zip文件下载请求失败")
        md_zip_content = md_zip_res.content

        # 2. ZIP 单独放在本次任务的 mineru_zip 目录，不与解压后的文档混放。
        md_zip_dir_obj = task_dir_obj / "mineru_zip"
        md_zip_dir_obj.mkdir(parents=True, exist_ok=True)
        md_zip_path_obj = md_zip_dir_obj / f"{local_file_path_obj.stem}.zip"

        # 3. 将响应中的二进制内容保存为本地 ZIP 文件。
        with open(md_zip_path_obj, "wb") as f:
            f.write(md_zip_content)
        return md_zip_path_obj

    @staticmethod
    def extract_zip(md_zip_path_obj, markdown_dir_obj):
        """解压 ZIP 到文档工作目录。"""
        # 目标目录已经在 process() 中完成清理和创建，这里只负责解压。
        with zipfile.ZipFile(md_zip_path_obj, "r") as zf:
            root = markdown_dir_obj.resolve()
            members = zf.infolist()
            if len(members) > 2000 or sum(m.file_size for m in members) > 100 * 1024 * 1024:
                raise ValidationBusinessError("解析附件过大")
            for member in members:
                target = (root / member.filename).resolve()
                if not target.is_relative_to(root) or (member.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValidationBusinessError("解析附件包含非法路径")
            zf.extractall(root)

    @staticmethod
    def normalize_mineru_output(markdown_dir_obj, local_file_path_obj):
        """把 MinerU 生成的 full.md 调整为约定的 Markdown 路径。"""
        # MinerU 固定生成 full.md，不包含原始文件名，不便于后续识别来源。
        origin_md_path_obj = markdown_dir_obj / "full.md"

        # 将 full.md 重命名为“原始文件名.md”，例如 manual.pdf → manual.md。
        new_md_path_obj = origin_md_path_obj.with_name(
            f"{local_file_path_obj.stem}.md"
        )  # 传文件名返回整个文件路径对象
        origin_md_path_obj.rename(new_md_path_obj)
        return new_md_path_obj

    def pdf_to_md(self, local_file_path_obj, markdown_dir_obj,task_dir_obj):
        """按顺序完成 PDF 上传、解析、下载、解压和结果整理。"""
        # 1. 上传 PDF，并取得本次异步解析任务的 batch_id。
        batch_id = self.batch_id
        if not batch_id:
            batch_id = self.upload_pdf_to_mineru(local_file_path_obj)
            self.batch_id = batch_id
            if self.checkpoint:
                self.checkpoint({"mineru_batch_id": batch_id})

        # 2. 等待 MinerU 解析完成，取得结果 ZIP 的下载地址。
        full_zip_url = self.wait_for_mineru_result(batch_id)

        # 3. 下载结果 ZIP 到本地工作区。
        md_zip_path_obj = self.download_zip(
            full_zip_url, task_dir_obj, local_file_path_obj
        )

        # 4. 将 ZIP 内容解压到当前文档的专属目录。
        self.extract_zip(md_zip_path_obj, markdown_dir_obj)

        # 5. 把 MinerU 的 full.md 重命名为“原始文件名.md”。
        markdown_path_obj = self.normalize_mineru_output(
            markdown_dir_obj, local_file_path_obj
        )
        return markdown_path_obj

    def docx_to_md(self, markdown_dir_obj, local_file_path_obj):
        """将 DOCX 转成 Markdown，并把文档中的图片保存到 images 目录。"""
        # 1. 确定 Markdown 和图片的输出位置。
        # 当前文档目录已由 process() 创建，这里只创建它下面的 images 目录。
        markdown_path_obj = markdown_dir_obj / f"{local_file_path_obj.stem}.md"
        images_dir_obj = markdown_dir_obj / "images"
        images_dir_obj.mkdir(parents=True, exist_ok=True)

        # image_count 既用于统计图片，也用于生成不重复的图片文件名。
        image_count = 0

        def save_image(image):
            """接收 Mammoth 解析出的图片，保存后返回 Markdown 使用的相对路径。"""
            nonlocal image_count
            image_count += 1

            # Mammoth 提供图片的 MIME 类型，这里将它转换成对应的文件扩展名。
            suffix = {
                "image/png": ".png",
                "image/jpeg": ".jpg",
                "image/gif": ".gif",
                "image/webp": ".webp",
            }.get(image.content_type, ".bin")
            image_path = images_dir_obj / f"image_{image_count}{suffix}"

            # image.open() 返回图片的二进制文件对象，将内容写入 images 目录。
            with image.open() as image_file:
                image_path.write_bytes(image_file.read())

            # Markdown 与 images 目录同级，因此返回相对于 Markdown 的图片路径。
            return {"src": f"images/{image_path.name}"}

        # 2. 使用 Mammoth 读取 DOCX 并转换为 HTML。
        # img_element(save_image) 会在 Mammoth 遇到图片时自动调用上面的回调函数。
        with open(local_file_path_obj, "rb") as f:
            result = mammoth.convert_to_html(
                f, convert_image=mammoth.images.img_element(save_image)
            )

        # 3. 将 Mammoth 输出的 HTML 转为 Markdown。
        # ATX 表示标题使用 # 语法；table_infer_header 用于识别表格表头。
        markdown_text = markdownify(
            result.value,
            heading_style="ATX",
            table_infer_header=True,
        )

        # 4. 使用 UTF-8 保存 Markdown，并把最终路径交给后续节点。
        markdown_path_obj.write_text(markdown_text, encoding="utf-8")
        return markdown_path_obj

    def process(self, state: IngestionState) -> dict[str, Any]:
        """校验公共输入、准备输出目录，再执行对应格式的转换流程。"""
        # 1. 取得固定工作区根目录，用于确认原文件所在的任务目录。
        workspace_dir = state.get("workspace_dir")
        if not workspace_dir:
            raise ValidationBusinessError("工作目录不能为空")

        workspace_dir_obj = Path(workspace_dir)
        workspace_dir_obj.mkdir(parents=True, exist_ok=True)

        # 2. 取得待转换的本地文件，并确认它确实存在且是普通文件。
        local_file_path = state.get("local_file_path")
        if not local_file_path:
            raise ValidationBusinessError("本地文件路径不能为空")

        local_file_path_obj = Path(local_file_path)
        if not local_file_path_obj.is_file():
            raise ValidationBusinessError("local_file_path不是普通文件或文件不存在")

        # Worker 已将原文件下载到 日期/task_id 目录，转换结果也放在该目录下。
        task_id = state.get("task_id")
        if not task_id:
            raise ValidationBusinessError("task_id不能为空")

        task_dir_obj = local_file_path_obj.parent
        if task_dir_obj.name != task_id or task_dir_obj.parent.parent != workspace_dir_obj:
            raise ValidationBusinessError("原文件不在当前任务的工作目录中")

        markdown_dir_obj = task_dir_obj / local_file_path_obj.stem

        # 3. 同一个文档重新执行时先清理旧结果，保证输出具有幂等性。
        # 各种待转换格式共用该目录准备逻辑。
        if not markdown_dir_obj.resolve().is_relative_to(task_dir_obj.resolve()):
            raise ValidationBusinessError("转换目录越界")
        if markdown_dir_obj.exists():
            shutil.rmtree(markdown_dir_obj)
        markdown_dir_obj.mkdir(parents=True, exist_ok=True)
        # 4. document_type 已由前一个检测节点识别并经过 Graph 路由。
        # Markdown绕过当前节点；PDF、DOCX和TXT在这里转换。
        document_type = state.get("document_type")
        if document_type == "pdf":
            markdown_path_obj = self.pdf_to_md(
                local_file_path_obj, markdown_dir_obj,task_dir_obj
            )
        elif document_type == "docx":
            markdown_path_obj = self.docx_to_md(markdown_dir_obj, local_file_path_obj)
        elif document_type == "txt":
            text = decode_text(local_file_path_obj.read_bytes())
            markdown_path_obj = markdown_dir_obj / f"{local_file_path_obj.stem}.md"
            markdown_path_obj.write_text(text_to_markdown(text), encoding="utf-8", newline="\n")
        else:
            raise ValidationBusinessError("不支持的文档转换类型")

        return {"markdown_path": str(markdown_path_obj)}

