import fitz  # PyMuPDF
import structlog

logger = structlog.get_logger(__name__)

class FallbackExtractionError(Exception):
    """Exception raised when fallback text extraction fails or yields no text."""
    pass

class PyMuPDFParser:
    """
    Fallback deterministic parser using PyMuPDF (fitz) to extract text
    when the primary Vision-Language Model fails.
    """
    def __init__(self):
        pass

    def extract_raw_text(self, file_path: str) -> str:
        """
        Extracts raw text from a PDF file by iterating through all pages.
        """
        try:
            doc = fitz.open(file_path)
            extracted_text = []
            
            for page_num in range(len(doc)):
                page = doc.load_page(page_num)
                text = page.get_text()
                if text:
                    extracted_text.append(text)
            
            doc.close()
            
            combined_text = "\n".join(extracted_text).strip()
            
            if not combined_text:
                raise FallbackExtractionError("No digital text layer found in PDF.")
                
            return combined_text
            
        except Exception as e:
            logger.error("pymupdf_extraction_failed", error=str(e), file_path=file_path)
            raise FallbackExtractionError(f"PyMuPDF failed to extract text: {str(e)}")

    def parse_to_markdown(self, file_path: str) -> str:
        """
        Wraps the extracted text in a basic Markdown structure so that 
        downstream LLM extractors receive a predictable format.
        """
        raw_text = self.extract_raw_text(file_path)
        
        # Wrap in a pseudo-markdown layout to mimic VLM output
        markdown_output = f"# Raw Extracted Resume Text\n\n{raw_text}\n"
        
        return markdown_output
