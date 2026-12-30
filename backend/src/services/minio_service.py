"""MinIO 对象存储服务。

负责文档原始文件的存储、下载、删除和临时访问链接生成。
使用单例模式管理 MinIO 客户端连接，并在首次访问时自动创建 bucket。
"""

import asyncio
import io
import logging
import os
import uuid
from minio import Minio
from minio.error import S3Error

from src.config import settings
from src.utils.async_singleton import AsyncSingleton
from src.utils.error_handling import ErrorSeverity, log_exception

logger = logging.getLogger("minio_service")


class MinioService(AsyncSingleton["MinioService"]):
    """MinIO 客户端封装，提供同步与异步文件操作。"""

    def __init__(self):
        self._client = None

    async def _async_init(self):
        """异步初始化 MinIO 客户端并确保 bucket 存在。"""
        self._client = self._create_client()
        await self._ensure_bucket_async()

    async def _ensure_bucket_async(self):
        """在线程池中执行 bucket 检查与创建，避免阻塞事件循环。"""
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, self._ensure_bucket)

    @staticmethod
    def _create_client():
        """根据配置创建 MinIO 客户端。"""
        return Minio(
            settings.minio.MINIO_ENDPOINT,
            access_key=settings.minio.MINIO_ACCESS_KEY,
            secret_key=settings.minio.MINIO_SECRET_KEY,
            secure=settings.minio.MINIO_SECURE
        )

    def _ensure_bucket(self):
        """确保配置的 bucket 已存在，不存在则自动创建。"""
        try:
            if not self._client.bucket_exists(settings.minio.MINIO_BUCKET_NAME):
                self._client.make_bucket(settings.minio.MINIO_BUCKET_NAME)
                logger.info(f"Created bucket: {settings.minio.MINIO_BUCKET_NAME}")
        except S3Error as e:
            # 建桶失败这里只报一句就往下走：真正的报错会推迟到 upload/download，
            # 到那时已经看不出是「桶不存在」，所以就地留下 bucket 名与错误码。
            log_exception(
                logger, e,
                action="minio.ensure_bucket",
                severity=ErrorSeverity.REPORTABLE,
                message="MinIO bucket 校验/创建失败，后续上传下载将不可用",
                bucket=settings.minio.MINIO_BUCKET_NAME,
            )

    def upload_file(self, file, file_id=None):
        """同步上传文件到 MinIO。

        对象键不含用户上传的原始文件名（可含空格/中文/超长/路径混淆字符，
        且属用户可控输入），改用扩展名 + 文档 ID 定位；展示名以 DB filename
        字段为准。存量对象的键已固化在 DB file_path，按原键照常读写。

        Args:
            file: FastAPI UploadFile 对象或类似文件对象。
            file_id: 可选文件 ID，默认自动生成 UUID。

        Returns:
            str: minio:// 协议的文件访问地址。
        """
        file_id = file_id or uuid.uuid4()
        ext = os.path.splitext(file.filename or "")[1].lower() or ".bin"
        file_key = f"documents/{file_id}/source{ext}"

        file.file.seek(0)

        self._client.put_object(
            settings.minio.MINIO_BUCKET_NAME,
            file_key,
            file.file,
            file.size,
            content_type=file.content_type
        )

        return f"minio://{settings.minio.MINIO_BUCKET_NAME}/{file_key}"

    def download_file(self, file_key, local_path):
        """同步下载文件到本地路径。"""
        actual_key = file_key.replace(f"minio://{settings.minio.MINIO_BUCKET_NAME}/", "")
        self._client.fget_object(settings.minio.MINIO_BUCKET_NAME, actual_key, local_path)

    def delete_file(self, file_key):
        """同步删除 MinIO 中的文件。"""
        actual_key = file_key.replace(f"minio://{settings.minio.MINIO_BUCKET_NAME}/", "")
        self._client.remove_object(settings.minio.MINIO_BUCKET_NAME, actual_key)

    def stat_object(self, file_key) -> dict:
        """读取对象元信息（大小/类型），不下载内容。

        下载接口需要先拿到 Content-Length 与 Content-Type 才能给出正确的响应头；
        对象不存在时抛 ``S3Error``（``NoSuchKey``），由调用方翻译成 404。
        """
        actual_key = file_key.replace(f"minio://{settings.minio.MINIO_BUCKET_NAME}/", "")
        stat = self._client.stat_object(settings.minio.MINIO_BUCKET_NAME, actual_key)
        return {
            "size": stat.size,
            "content_type": stat.content_type,
            "last_modified": stat.last_modified,
        }

    def open_object(self, file_key, chunk_size: int = 64 * 1024):
        """流式产出对象内容（不落盘、不整块读进内存）。

        返回的是**同步生成器**：调用方若在事件循环中消费，需要
        ``starlette.concurrency.iterate_in_threadpool`` 包一层，
        否则每读一块都会阻塞事件循环（大文件下载时会拖住整个 API）。

        客户端中途断开时生成器会被 ``close()``，``finally`` 里释放连接，
        避免连接泄漏到 urllib3 连接池里慢慢占满。
        """
        actual_key = file_key.replace(f"minio://{settings.minio.MINIO_BUCKET_NAME}/", "")
        response = self._client.get_object(settings.minio.MINIO_BUCKET_NAME, actual_key)
        try:
            for chunk in response.stream(chunk_size):
                if chunk:
                    yield chunk
        finally:
            response.close()
            response.release_conn()

    def iter_objects(self, prefix: str = "", max_objects: int = 0):
        """流式遍历桶内对象，逐个产出 ``(object_key, size)``。

        供一致性巡检等离线工具使用：list_objects 内部按 1000 条分页拉取，
        调用方不必关心 continuation token；``max_objects`` > 0 时到量即停
        （避免误跑超大桶时长时间占用连接）。
        """
        for index, obj in enumerate(
            self._client.list_objects(
                settings.minio.MINIO_BUCKET_NAME, prefix=prefix, recursive=True
            )
        ):
            if max_objects and index >= max_objects:
                logger.warning(
                    "MinIO 对象遍历达到上限 %d，结果可能不完整（prefix=%s）",
                    max_objects, prefix,
                )
                return
            yield obj.object_name, obj.size

    def get_file_url(self, file_key, expires=3600):
        """同步生成带签名的临时访问 URL。

        Args:
            file_key: minio:// 协议的文件地址。
            expires: 链接有效期（秒），默认 1 小时。
        """
        from datetime import timedelta

        actual_key = file_key.replace(f"minio://{settings.minio.MINIO_BUCKET_NAME}/", "")
        delta = expires if isinstance(expires, timedelta) else timedelta(seconds=expires)
        return self._client.presigned_get_object(settings.minio.MINIO_BUCKET_NAME, actual_key, expires=delta)

    def file_exists(self, file_key):
        """同步检查文件是否存在。"""
        try:
            actual_key = file_key.replace(f"minio://{settings.minio.MINIO_BUCKET_NAME}/", "")
            self._client.stat_object(settings.minio.MINIO_BUCKET_NAME, actual_key)
            return True
        except S3Error as e:
            if e.code == "NoSuchKey":
                return False
            raise

    async def upload_file_async(self, file, file_id=None):
        """异步上传文件（在线程池中执行同步操作）。"""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None,
            self.upload_file,
            file,
            file_id
        )

    async def download_file_async(self, file_key, local_path):
        """异步下载文件。"""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None,
            self.download_file,
            file_key,
            local_path
        )

    async def delete_file_async(self, file_key):
        """异步删除文件。"""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None,
            self.delete_file,
            file_key
        )

    async def get_file_url_async(self, file_key, expires=3600):
        """异步生成临时访问 URL。"""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None,
            self.get_file_url,
            file_key,
            expires
        )

    async def file_exists_async(self, file_key):
        """异步检查文件是否存在。"""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None,
            self.file_exists,
            file_key
        )

    # ------------------------------------------------------------------
    # 文本对象读写（P2 LLM-Wiki：wiki/{kb_id}/{page_id}.md 正文持久化）
    # ------------------------------------------------------------------
    def upload_text(self, key, content, content_type="text/markdown; charset=utf-8"):
        """同步写入文本对象（覆盖写）。key 为不含 bucket 的对象路径。"""
        data = content.encode("utf-8")
        self._client.put_object(
            settings.minio.MINIO_BUCKET_NAME,
            key,
            io.BytesIO(data),
            length=len(data),
            content_type=content_type,
        )
        return key

    def download_text(self, key):
        """同步读取文本对象，不存在时返回 None。"""
        try:
            response = self._client.get_object(settings.minio.MINIO_BUCKET_NAME, key)
            try:
                return response.read().decode("utf-8")
            finally:
                response.close()
                response.release_conn()
        except S3Error as e:
            if e.code in ("NoSuchKey", "NoSuchObject"):
                return None
            raise

    async def upload_text_async(self, key, content):
        """异步写入文本对象。"""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self.upload_text, key, content)

    async def download_text_async(self, key):
        """异步读取文本对象。"""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self.download_text, key)

    # ------------------------------------------------------------------
    # 二进制对象读写与前缀清理（P1-04 个人随笔图片附件）
    # ------------------------------------------------------------------
    def upload_bytes(self, key, data: bytes, content_type: str = "application/octet-stream"):
        """同步写入二进制对象（不保存用户原文件名/元数据）。"""
        self._client.put_object(
            settings.minio.MINIO_BUCKET_NAME,
            key,
            io.BytesIO(data),
            length=len(data),
            content_type=content_type,
        )
        return key

    def download_bytes(self, key):
        """同步读取二进制对象；对象不存在返回 None。"""
        try:
            response = self._client.get_object(settings.minio.MINIO_BUCKET_NAME, key)
            try:
                return response.read()
            finally:
                response.close()
                response.release_conn()
        except S3Error as e:
            if e.code in ("NoSuchKey", "NoSuchObject"):
                return None
            raise

    async def upload_bytes_async(self, key, data: bytes, content_type: str = "application/octet-stream"):
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self.upload_bytes, key, data, content_type)

    async def download_bytes_async(self, key):
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self.download_bytes, key)

    def delete_prefix(self, prefix: str) -> int:
        """同步删除指定前缀下全部对象，返回删除数量（幂等跳过不存在）。"""
        removed = 0
        for obj in list(self._client.list_objects(
            settings.minio.MINIO_BUCKET_NAME, prefix=prefix, recursive=True
        )):
            self._client.remove_object(settings.minio.MINIO_BUCKET_NAME, obj.object_name)
            removed += 1
        return removed

    async def delete_prefix_async(self, prefix: str):
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self.delete_prefix, prefix)
