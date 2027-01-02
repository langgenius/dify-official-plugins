"""PPTX document extractor."""

from io import BytesIO
from urllib.parse import urlparse

from pptx import Presentation
from pptx.oxml.ns import qn

from tools.document import Document, ExtractorResult
from tools.extractor_base import BaseExtractor
from tools.helpers import render_markdown_table


class PPTXExtractor(BaseExtractor):
    def extract(self) -> ExtractorResult:
        content, image_files = self._parse_pptx()
        return ExtractorResult(
            md_content=content,
            documents=[
                Document(
                    page_content=content,
                    metadata={"source": self.context.file_name},
                )
            ],
            img_list=image_files,
        )

    def _extract_images(self, presentation):
        image_map = {}
        image_files = []
        image_service = self.context.image_service
        if image_service is None:
            return image_map, image_files

        for slide_index, slide in enumerate(presentation.slides):
            for shape in slide.shapes:
                image = getattr(shape, "image", None)
                if image is None:
                    continue
                asset = image_service.upload_embedded(
                    image.blob,
                    extension=image.ext,
                    source=f"{self.context.file_name}:slide-{slide_index + 1}",
                )
                if asset:
                    image_map[(slide_index, shape.shape_id)] = asset.markdown
                    image_files.append(asset.file)
        return image_map, image_files

    @classmethod
    def _table_to_markdown(cls, table) -> str:
        if not table.rows:
            return ""

        def cell_text(cell):
            paragraphs = []
            for paragraph in cell.text_frame.paragraphs:
                runs = iter(paragraph.runs)
                paragraphs.append(
                    "".join(
                        cls._format_run(next(runs)) if child.tag == qn("a:r") else child.text
                        for child in paragraph._p.content_children
                    )
                )
            return "\n".join(paragraphs).strip()

        headers = [cell_text(cell) for cell in table.rows[0].cells]
        rows = [[cell_text(cell) for cell in row.cells] for row in list(table.rows)[1:]]
        return render_markdown_table(headers, rows)

    def _parse_pptx(self) -> tuple[str, list]:
        presentation = Presentation(BytesIO(self.context.file_bytes))
        image_map, image_files = self._extract_images(presentation)
        content: list[str] = []

        for slide_index, slide in enumerate(presentation.slides):
            slide_content: list[str] = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for paragraph in shape.text_frame.paragraphs:
                        paragraph_text = "".join(
                            self._format_run(run) for run in paragraph.runs
                        ).strip()
                        if paragraph_text:
                            slide_content.append(paragraph_text)

                image_markdown = image_map.get((slide_index, shape.shape_id))
                if image_markdown:
                    slide_content.append(image_markdown)

                if shape.has_table:
                    table_markdown = self._table_to_markdown(shape.table)
                    if table_markdown:
                        slide_content.append(table_markdown.rstrip())

            if slide_content:
                content.append(f"# Slide {slide_index + 1}\n" + "\n".join(slide_content))
        return "\n\n".join(content), image_files

    @classmethod
    def _format_run(cls, run) -> str:
        run_text = run.text or ""
        try:
            address = run.hyperlink.address
        except KeyError:
            address = None
        if address and cls._is_safe_hyperlink(address):
            return f"[{run_text}]({address})"
        return run_text

    @staticmethod
    def _is_safe_hyperlink(url: str) -> bool:
        try:
            parsed = urlparse(url)
        except ValueError:
            return False
        if parsed.scheme.casefold() == "mailto":
            return bool(parsed.path)
        return parsed.scheme.casefold() in {"http", "https"} and bool(parsed.netloc)
