#!/usr/bin/env python3
from pathlib import Path
import sys

src = Path(sys.argv[1] if len(sys.argv) > 1 else 'FoodNextSpider.py')
out = Path(sys.argv[2] if len(sys.argv) > 2 else 'FoodNextSpider_v2_2.py')
s = src.read_text(encoding='utf-8')
if '"schema_version": "2.1.1"' not in s:
    raise SystemExit('此升級器僅適用 FoodNextSpider v2.1.1')

s=s.replace('import argparse\n','import argparse\nimport base64\nimport binascii\n',1)
s=s.replace('import sys\n','import sys\nfrom io import BytesIO\n',1)
s=s.replace('import requests\n','import requests\nfrom PIL import Image\n',1)

old='''            image_urls = [
                image_url
                for image_url in dict.fromkeys(
                    metadata_hero + captioned_image_urls + rendered_image_urls
                )
                if self._is_downloadable_image_url(image_url)
            ]'''
new='''            image_urls = list(dict.fromkeys(
                metadata_hero + captioned_image_urls + rendered_image_urls
            ))'''
if old not in s: raise SystemExit('找不到 v2.1.1 image_urls 合併區段')
s=s.replace(old,new,1)

marker='''    @staticmethod
    def _is_downloadable_image_url(value: Optional[str]) -> bool:'''
helper='''    @staticmethod
    def _decode_data_image(value: str) -> Optional[tuple[bytes, str]]:
        """解碼並驗證 data:image Base64；排除極小 placeholder。"""
        match = re.fullmatch(
            r"data:(image/(?:jpeg|png|webp|gif|avif));base64,(.+)",
            value.strip(), flags=re.IGNORECASE | re.DOTALL,
        )
        if not match:
            return None
        mime_type = match.group(1).lower()
        try:
            raw = base64.b64decode(match.group(2), validate=True)
            with Image.open(BytesIO(raw)) as image:
                image.verify()
            with Image.open(BytesIO(raw)) as image:
                width, height = image.size
            if width < 240 or height < 140 or len(raw) < 8000:
                return None
            return raw, mime_type
        except (binascii.Error, ValueError, OSError):
            return None

    @staticmethod
    def _data_image_filename(index: int, mime_type: str, digest: str) -> str:
        ext = {"image/jpeg":".jpg","image/png":".png","image/webp":".webp",
               "image/gif":".gif","image/avif":".avif"}.get(mime_type, ".img")
        return f"{index:03d}_embedded_{digest[:10]}{ext}"

'''
if marker not in s: raise SystemExit('找不到 _is_downloadable_image_url')
s=s.replace(marker,helper+marker,1)

old='''        for index, image_url in enumerate(image_urls, 1):
            if not self._is_downloadable_image_url(image_url):'''
new='''        for index, image_url in enumerate(image_urls, 1):
            if image_url.strip().lower().startswith("data:image/"):
                decoded = self._decode_data_image(image_url)
                if decoded is None:
                    logging.debug("文章 %s 略過無效或過小的 Base64 圖片", article_id)
                    continue
                content, content_type = decoded
                digest = hashlib.sha256(content).hexdigest()
                if digest in downloaded_hashes:
                    logging.debug("文章 %s 略過內容重複的 Base64 圖片", article_id)
                    continue
                downloaded_hashes.add(digest)
                target = article_dir / self._data_image_filename(index, content_type, digest)
                target.write_bytes(content)
                results.append(target.as_posix())
                logging.info("文章 %s 保存 Base64 內文圖：%s（%d bytes）",
                             article_id, target.name, len(content))
                continue
            if not self._is_downloadable_image_url(image_url):'''
if old not in s: raise SystemExit('找不到 _download_images 迴圈')
s=s.replace(old,new,1)

old='''                if not raw or raw.strip().lower().startswith(("data:", "blob:", "javascript:")):
                    continue
                parts = urlsplit(urljoin(article_url, raw))
                url = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))'''
new='''                if not raw or raw.strip().lower().startswith(("blob:", "javascript:")):
                    continue
                if raw.strip().lower().startswith("data:image/"):
                    url = raw.strip()
                else:
                    parts = urlsplit(urljoin(article_url, raw))
                    url = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))'''
if old not in s: raise SystemExit('找不到 caption Base64 排除區段')
s=s.replace(old,new,1)

s=s.replace('''                            if (!value || value.startsWith('data:') || value.startsWith('blob:')) return;
                            const absolute = new URL(value, location.href).href;''','''                            if (!value || value.startsWith('blob:')) return;
                            if (value.startsWith('data:image/')) {
                                if (!results.includes(value)) results.push(value);
                                return;
                            }
                            const absolute = new URL(value, location.href).href;''',1)

s=s.replace('''                            if (!source) continue;
                            const imageUrl = new URL(source, location.href);
                            if (imageUrl.origin !== location.origin) continue;''','''                            if (!source) continue;
                            const embedded = source.startsWith('data:image/');
                            const imageUrl = embedded ? null : new URL(source, location.href);
                            if (imageUrl && imageUrl.origin !== location.origin) continue;''',1)

s=s.replace('"schema_version": "2.1.1"','"schema_version": "2.2"',1)
out.write_text(s,encoding='utf-8')
compile(s,str(out),'exec')
print(f'已產生 {out}')
