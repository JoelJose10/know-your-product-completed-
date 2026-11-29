import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.extraction import TextChunker


class ChunkTextTerminationTest(unittest.TestCase):
    def test_sentence_break_then_unpunctuated_block_terminates(self):
        # One sentence break, then a table-like run with no further separators.
        text = (
            "Product requirements. "
            + "x" * 400
            + ". "
            + "id,name,status,owner,updated_at,region,size_bytes,retention_days,checksum " * 40
        )
        chunks = TextChunker(chunk_size=1000, chunk_overlap=200).chunk_text(text)

        self.assertTrue(chunks)
        # A correct chunker yields a handful of chunks, not thousands of
        # duplicates of the same 200 characters.
        self.assertLess(len(chunks), 20)

    def test_overlap_not_smaller_than_chunk_still_terminates(self):
        text = "a" * 500 + ". " + "b" * 500 + ". " + "c" * 900
        chunks = TextChunker(chunk_size=300, chunk_overlap=300).chunk_text(text)

        self.assertTrue(chunks)

    def test_overlapping_sentences_are_chunked(self):
        text = ". ".join(f"sentence number {i} of the document" for i in range(60))
        chunks = TextChunker(chunk_size=200, chunk_overlap=50).chunk_text(text)

        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk["content"]), 200)
        # Chunks advance through the text instead of repeating one span.
        starts = [chunk["start_char"] for chunk in chunks]
        self.assertEqual(starts, sorted(starts))
        self.assertEqual(len(starts), len(set(starts)))


if __name__ == "__main__":
    unittest.main()
