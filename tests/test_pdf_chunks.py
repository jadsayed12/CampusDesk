import unittest
from unittest.mock import Mock, patch

from read_pdf import CHUNK_SIZE, CHUNK_OVERLAP, extract_pages, split_page
from services.answers import answer_from_pages


class PDFChunks(unittest.TestCase):
    def test_short_pages_and_blank_pages(self):
        reader = Mock()
        reader.pages = [Mock() for _ in range(3)]
        for page, text in zip(reader.pages, ["Introduction", "   ", "Conclusion"]):
            page.extract_text.return_value = text
        passages = extract_pages(reader, "guide.pdf", "id")
        self.assertEqual([(p.number, p.chunk_number, p.text) for p in passages],
                         [(1, 1, "Introduction"), (3, 1, "Conclusion")])

    def test_boundary_and_overlap(self):
        text = "A" * CHUNK_SIZE
        self.assertEqual(list(split_page(text)), [text])
        chunks = list(split_page(text + "B"))
        self.assertEqual(chunks, [text, "A" * CHUNK_OVERLAP + "B"])
        line = "The workshop meets at the west entrance."
        chunks = list(split_page("Read this. " * 80 + line))
        self.assertIn(line, chunks[1])
        self.assertTrue(all(len(chunk) <= CHUNK_SIZE for chunk in chunks))

    @patch("services.answers.ollama_request")
    def test_late_fact_reaches_prompt_and_keeps_page_number(self, ollama):
        reader = Mock()
        reader.pages = [Mock(), Mock()]
        reader.pages[0].extract_text.return_value = "Introduction"
        reader.pages[1].extract_text.return_value = "Campus facilities. " * 200 + "Booking reference: NEBULA-7429."
        passages = extract_pages(reader, "guide.pdf", "doc")
        last = passages[-1]
        self.assertGreater(last.chunk_number, 1)
        self.assertEqual((last.number, last.document_id), (2, "doc"))
        ollama.return_value = {"response": '{"answer":"NEBULA-7429","source_ids":[1]}'}
        _, citations = answer_from_pages("What is the booking reference?", [last])
        self.assertIn("NEBULA-7429", ollama.call_args.args[1]["prompt"])
        self.assertEqual(citations, [last])
