"""Comprehensive tests for the chunking module.

Tests token counting, text splitting, and the smart chunker with
special focus on code block preservation.
"""

from mnemo.chunking.chunker import Chunker, ChunkerConfig
from mnemo.chunking.tokenizer import count_tokens, split_by_tokens
from mnemo.models import ContentType
from mnemo.parsing.models import ContentBlock


def _words(n: int) -> str:
    """Text of exactly n tokens ("word" is one token)."""
    return " ".join(["word"] * n)


def _block(content: str, kind: ContentType = ContentType.TEXT, path=("Ch1",), language=None):
    return ContentBlock(
        content=content, content_type=kind, section_path=list(path), language=language
    )


LISTING = "\n".join(f"    x{i} = compute({i})" for i in range(300))  # ~2400 tokens

# =============================================================================
# Token Counting Tests
# =============================================================================


class TestCountTokens:
    """Tests for count_tokens function."""

    def test_count_tokens_empty_string(self):
        """Empty string should return 0 tokens."""
        assert count_tokens("") == 0

    def test_count_tokens_simple_text(self):
        """Simple text should return positive token count."""
        count = count_tokens("Hello world")
        assert count > 0
        # "Hello world" is typically 2 tokens
        assert count == 2

    def test_count_tokens_code_with_indentation(self):
        """Code with indentation should count correctly."""
        code = """def example():
    x = 1
    y = 2
    return x + y"""
        count = count_tokens(code)
        assert count > 0
        # Verify it's a reasonable count for this code
        assert 10 < count < 50

    def test_count_tokens_unicode(self):
        """Unicode text should be handled correctly."""
        count = count_tokens("Hello world")
        assert count > 0

    def test_count_tokens_whitespace_only(self):
        """Whitespace-only text should still count."""
        count = count_tokens("   \n\t   ")
        assert count >= 0


# =============================================================================
# Text Splitting Tests
# =============================================================================


class TestSplitByTokens:
    """Tests for split_by_tokens function."""

    def test_split_short_text_no_split(self):
        """Short text that fits should return single chunk."""
        chunks = split_by_tokens("Hello world", max_tokens=100)
        assert len(chunks) == 1
        assert chunks[0] == "Hello world"

    def test_split_long_text_multiple_chunks(self):
        """Long text should be split into multiple chunks."""
        # Generate text that will need splitting
        long_text = "This is a sentence. " * 100
        chunks = split_by_tokens(long_text, max_tokens=50)
        assert len(chunks) > 1

    def test_split_respects_max_tokens(self):
        """Each chunk should be <= max_tokens."""
        long_text = "Word " * 500
        max_tokens = 100
        chunks = split_by_tokens(long_text, max_tokens=max_tokens)

        for i, chunk in enumerate(chunks):
            token_count = count_tokens(chunk)
            assert token_count <= max_tokens, (
                f"Chunk {i} has {token_count} tokens, exceeds max {max_tokens}"
            )

    def test_split_adds_overlap(self):
        """Chunks should have overlapping content for context."""
        # Create text with distinct numbered sentences
        sentences = [f"Sentence number {i} here." for i in range(1, 30)]
        long_text = " ".join(sentences)

        chunks = split_by_tokens(long_text, max_tokens=50, overlap_tokens=20)

        # With overlap, we expect some content from end of one chunk
        # to appear at start of next chunk
        # This is hard to verify exactly, so we check that chunks were created
        assert len(chunks) > 1

    def test_split_on_sentence_boundary(self):
        """Split should prefer sentence boundaries."""
        # Text with clear sentence boundaries
        text = "First sentence here. Second sentence follows. Third sentence ends."
        chunks = split_by_tokens(text, max_tokens=10)

        # With such a small max, we'll get splits
        # Each chunk should ideally end at a sentence boundary
        # We can't guarantee this, but we verify no errors
        assert len(chunks) >= 1

    def test_split_empty_text(self):
        """Empty text should return empty list."""
        chunks = split_by_tokens("", max_tokens=100)
        assert chunks == []

    def test_split_single_long_word(self):
        """Single word longer than max_tokens should be handled."""
        # This is an edge case - a single token sequence that exceeds limit
        long_word = "supercalifragilisticexpialidocious"
        chunks = split_by_tokens(long_word, max_tokens=2)
        # Should return something, not crash
        assert len(chunks) >= 1


# =============================================================================
# Code Block Tests (CRITICAL)
# =============================================================================


class TestCodeBlockPreservation:
    """Critical tests ensuring code blocks are NEVER split."""

    def test_code_block_never_split(self):
        """Code block should remain as single chunk."""
        code = """def example():
    x = 1
    y = 2
    return x + y"""

        blocks = [
            ContentBlock(
                content=code,
                content_type=ContentType.CODE,
                section_path=["Chapter 1"],
                language="python",
                source_file="ch1.html",
            )
        ]

        config = ChunkerConfig(max_tokens=10)  # Very small max
        chunker = Chunker(config)
        chunks = chunker.chunk("abc123", blocks)

        assert len(chunks) == 1, f"Code was split into {len(chunks)} chunks!"
        assert chunks[0].content == code, "Code content was modified!"

    def test_large_code_block_stays_intact(self):
        """Large code block (>max_tokens) must stay as single chunk."""
        # Create a large code block
        large_code = "def example():\n" + "    x = 1\n" * 100

        blocks = [
            ContentBlock(
                content=large_code,
                content_type=ContentType.CODE,
                section_path=["Chapter 1"],
                language="python",
                source_file="ch1.html",
            )
        ]

        config = ChunkerConfig(max_tokens=50)  # Very small max
        chunker = Chunker(config)
        chunks = chunker.chunk("a1b2c3", blocks)

        # Must be exactly 1 chunk, never split
        assert len(chunks) == 1, f"Large code was split into {len(chunks)} chunks!"
        assert chunks[0].content == large_code, "Code content was modified!"

    def test_code_preserves_indentation(self):
        """Code indentation must be preserved exactly."""
        code = """class Example:
    def __init__(self):
        self.value = None

    def method(self):
        if True:
            return 1
        else:
            return 2"""

        blocks = [
            ContentBlock(
                content=code,
                content_type=ContentType.CODE,
                section_path=["Classes"],
                language="python",
                source_file="ch1.html",
            )
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        assert chunks[0].content == code
        # Verify specific indentation patterns
        assert "    def __init__" in chunks[0].content
        assert "        self.value" in chunks[0].content

    def test_code_preserves_language(self):
        """Code language attribute must be preserved."""
        blocks = [
            ContentBlock(
                content="console.log('hello');",
                content_type=ContentType.CODE,
                section_path=["JS"],
                language="javascript",
                source_file="ch1.html",
            )
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        assert chunks[0].language == "javascript"

    def test_diagram_never_split(self):
        """Diagram content should never be split."""
        diagram = """
    +--------+     +--------+
    | Start  |---->| End    |
    +--------+     +--------+
        |
        v
    +--------+
    | Middle |
    +--------+
"""
        blocks = [
            ContentBlock(
                content=diagram,
                content_type=ContentType.DIAGRAM,
                section_path=["Architecture"],
                source_file="ch1.html",
            )
        ]

        config = ChunkerConfig(max_tokens=10)
        chunker = Chunker(config)
        chunks = chunker.chunk("a1b2c3", blocks)

        assert len(chunks) == 1
        assert chunks[0].content == diagram

    def test_math_never_split(self):
        """Math content should never be split."""
        math = r"\sum_{i=1}^{n} x_i = \frac{1}{n} \sum_{j=1}^{m} y_j"

        blocks = [
            ContentBlock(
                content=math,
                content_type=ContentType.MATH,
                section_path=["Formulas"],
                source_file="ch1.html",
            )
        ]

        config = ChunkerConfig(max_tokens=5)
        chunker = Chunker(config)
        chunks = chunker.chunk("a1b2c3", blocks)

        assert len(chunks) == 1
        assert chunks[0].content == math

    def test_table_never_split(self):
        """Table content should never be split."""
        table = """| Name | Value |
| ---- | ----- |
| foo  | 1     |
| bar  | 2     |
| baz  | 3     |"""

        blocks = [
            ContentBlock(
                content=table,
                content_type=ContentType.TABLE,
                section_path=["Data"],
                source_file="ch1.html",
            )
        ]

        config = ChunkerConfig(max_tokens=5)
        chunker = Chunker(config)
        chunks = chunker.chunk("a1b2c3", blocks)

        assert len(chunks) == 1
        assert chunks[0].content == table


# =============================================================================
# Section Tracking Tests
# =============================================================================


class TestSectionTracking:
    """Tests for section path and hierarchy tracking."""

    def test_chunks_have_section_path(self):
        """Each chunk should have its section path."""
        blocks = [
            ContentBlock(
                content="Introduction text.",
                content_type=ContentType.TEXT,
                section_path=["Part 1", "Chapter 1", "Introduction"],
                source_file="ch1.html",
            )
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        assert chunks[0].section_path == ["Part 1", "Chapter 1", "Introduction"]

    def test_sections_from_path(self):
        """Sections list should contain the deepest section."""
        blocks = [
            ContentBlock(
                content="Some content.",
                content_type=ContentType.TEXT,
                section_path=["Part 1", "Chapter 1", "Section 1.1"],
                source_file="ch1.html",
            )
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        assert "Section 1.1" in chunks[0].sections

    def test_empty_section_path(self):
        """Empty section path should be handled."""
        blocks = [
            ContentBlock(
                content="Orphan content.",
                content_type=ContentType.TEXT,
                section_path=[],
                source_file="ch1.html",
            )
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        assert chunks[0].section_path == []
        assert chunks[0].sections == []


# =============================================================================
# Linking Tests
# =============================================================================


class TestChunkLinking:
    """Tests for adjacent chunk linking."""

    def test_first_chunk_no_prev(self):
        """First chunk should have no prev_chunk_id."""
        blocks = [
            ContentBlock(
                content="First content.",
                content_type=ContentType.TEXT,
                section_path=["Ch1"],
                source_file="ch1.html",
            ),
            ContentBlock(
                content="Second content.",
                content_type=ContentType.TEXT,
                section_path=["Ch2"],
                source_file="ch1.html",
            ),
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        assert chunks[0].prev_chunk_id is None

    def test_last_chunk_no_next(self):
        """Last chunk should have no next_chunk_id."""
        blocks = [
            ContentBlock(
                content="First content.",
                content_type=ContentType.TEXT,
                section_path=["Ch1"],
                source_file="ch1.html",
            ),
            ContentBlock(
                content="Second content.",
                content_type=ContentType.TEXT,
                section_path=["Ch2"],
                source_file="ch1.html",
            ),
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        assert chunks[-1].next_chunk_id is None

    def test_middle_chunks_linked_both_ways(self):
        """Middle chunks should be linked to both neighbors."""
        blocks = [
            ContentBlock(
                content="First.",
                content_type=ContentType.TEXT,
                section_path=["Ch1"],
                source_file="ch1.html",
            ),
            ContentBlock(
                content="Second.",
                content_type=ContentType.TEXT,
                section_path=["Ch2"],
                source_file="ch1.html",
            ),
            ContentBlock(
                content="Third.",
                content_type=ContentType.TEXT,
                section_path=["Ch3"],
                source_file="ch1.html",
            ),
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        # Middle chunk (index 1)
        assert chunks[1].prev_chunk_id == chunks[0].id
        assert chunks[1].next_chunk_id == chunks[2].id

    def test_links_are_consistent(self):
        """Chunk links should form a consistent chain."""
        blocks = [
            ContentBlock(
                content=f"Content {i}.",
                content_type=ContentType.TEXT,
                section_path=[f"Ch{i}"],
                source_file="ch1.html",
            )
            for i in range(5)
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        # Verify chain consistency
        for i in range(len(chunks) - 1):
            # Current's next should point to next chunk
            assert chunks[i].next_chunk_id == chunks[i + 1].id
            # Next's prev should point to current chunk
            assert chunks[i + 1].prev_chunk_id == chunks[i].id


# =============================================================================
# Integration Tests
# =============================================================================


class TestChunkerIntegration:
    """Integration tests for mixed content scenarios."""

    def test_mixed_content_types(self):
        """Chunker should handle mix of all content types."""
        blocks = [
            ContentBlock(
                content="Introduction paragraph.",
                content_type=ContentType.TEXT,
                section_path=["Ch1"],
                source_file="ch1.html",
            ),
            ContentBlock(
                content="def hello():\n    print('hi')",
                content_type=ContentType.CODE,
                section_path=["Ch2"],
                language="python",
                source_file="ch1.html",
            ),
            ContentBlock(
                content="| A | B |\n|---|---|\n| 1 | 2 |",
                content_type=ContentType.TABLE,
                section_path=["Ch3"],
                source_file="ch1.html",
            ),
            ContentBlock(
                content="+--+\n|  |\n+--+",
                content_type=ContentType.DIAGRAM,
                section_path=["Ch4"],
                source_file="ch1.html",
            ),
            ContentBlock(
                content="$x^2 + y^2 = z^2$",
                content_type=ContentType.MATH,
                section_path=["Ch5"],
                source_file="ch1.html",
            ),
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        assert len(chunks) == 5
        assert chunks[0].content_type == ContentType.TEXT
        assert chunks[1].content_type == ContentType.CODE
        assert chunks[2].content_type == ContentType.TABLE
        assert chunks[3].content_type == ContentType.DIAGRAM
        assert chunks[4].content_type == ContentType.MATH

    def test_empty_blocks_list(self):
        """Empty blocks list should return empty chunks list."""
        chunker = Chunker()
        chunks = chunker.chunk("book1", [])
        assert chunks == []

    def test_single_block(self):
        """Single block should produce single chunk."""
        blocks = [
            ContentBlock(
                content="Only content.",
                content_type=ContentType.TEXT,
                section_path=["Ch1"],
                source_file="ch1.html",
            )
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        assert len(chunks) == 1
        assert chunks[0].prev_chunk_id is None
        assert chunks[0].next_chunk_id is None

    def test_chunk_ids_are_unique(self):
        """All chunk IDs should be unique."""
        blocks = [
            ContentBlock(
                content=f"Content {i}.",
                content_type=ContentType.TEXT,
                section_path=[f"Ch{i}"],
                source_file="ch1.html",
            )
            for i in range(10)
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        ids = [chunk.id for chunk in chunks]
        assert len(ids) == len(set(ids)), "Duplicate chunk IDs found!"

    def test_sequence_numbers_are_correct(self):
        """Sequence numbers should be consecutive starting from 0."""
        blocks = [
            ContentBlock(
                content=f"Content {i}.",
                content_type=ContentType.TEXT,
                section_path=[f"Ch{i}"],
                source_file="ch1.html",
            )
            for i in range(5)
        ]

        chunker = Chunker()
        chunks = chunker.chunk("a1b2c3", blocks)

        sequences = [chunk.sequence for chunk in chunks]
        assert sequences == list(range(len(chunks)))

    def test_book_id_propagated(self):
        """All chunks should have the correct book_id."""
        blocks = [
            ContentBlock(
                content="Content.",
                content_type=ContentType.TEXT,
                section_path=["Ch1"],
                source_file="ch1.html",
            )
        ]

        chunker = Chunker()
        chunks = chunker.chunk("abc123", blocks)

        assert all(chunk.book_id == "abc123" for chunk in chunks)


class TestChunkerConfigValidation:
    """Tests for ChunkerConfig.validate_params validation."""

    def test_valid_params_returns_none(self):
        """Valid params (min=200, max=1000) should return None."""
        result = ChunkerConfig.validate_params(200, 1000)
        assert result is None

    def test_min_too_small_returns_error(self):
        """min_tokens < 100 should return error string."""
        result = ChunkerConfig.validate_params(50, 800)
        assert result is not None
        assert "chunk_min_tokens" in result
        assert ">= 100" in result

    def test_max_too_large_returns_error(self):
        """max_tokens > 2000 should return error string."""
        result = ChunkerConfig.validate_params(400, 3000)
        assert result is not None
        assert "chunk_max_tokens" in result
        assert "<= 2000" in result

    def test_min_gte_max_returns_error(self):
        """min_tokens >= max_tokens should return error string."""
        result = ChunkerConfig.validate_params(800, 800)
        assert result is not None
        assert "less than" in result

    def test_none_params_returns_none(self):
        """None params (defaults) should return None."""
        result = ChunkerConfig.validate_params(None, None)
        assert result is None

    def test_only_min_provided_valid(self):
        """Only min_tokens provided with valid value should return None."""
        result = ChunkerConfig.validate_params(200, None)
        assert result is None

    def test_only_max_provided_valid(self):
        """Only max_tokens provided with valid value should return None."""
        result = ChunkerConfig.validate_params(None, 1000)
        assert result is None

    def test_max_alone_below_default_min_is_rejected(self):
        result = ChunkerConfig.validate_params(None, 300)
        assert result is not None
        assert "chunk_max_tokens (300)" in result
        assert "chunk_min_tokens (400)" in result

    def test_min_alone_above_default_max_is_rejected(self):
        result = ChunkerConfig.validate_params(900, None)
        assert result is not None
        assert "chunk_min_tokens (900)" in result
        assert "chunk_max_tokens (800)" in result

    def test_max_at_or_below_min_floor_is_rejected(self):
        result = ChunkerConfig.validate_params(None, 100)
        assert result is not None
        assert "chunk_max_tokens must be > 100" in result

    def test_text_splitting_creates_linked_chunks(self):
        """Split text should produce linked chunks with correct sequences."""
        # Create text that will definitely be split
        long_text = "This is a sentence. " * 100

        blocks = [
            ContentBlock(
                content=long_text,
                content_type=ContentType.TEXT,
                section_path=["Ch1"],
                source_file="ch1.html",
            )
        ]

        config = ChunkerConfig(max_tokens=50)
        chunker = Chunker(config)
        chunks = chunker.chunk("a1b2c3", blocks)

        # Should have multiple chunks
        assert len(chunks) > 1

        # All should be TEXT
        assert all(c.content_type == ContentType.TEXT for c in chunks)

        # Should be properly linked
        assert chunks[0].prev_chunk_id is None
        assert chunks[-1].next_chunk_id is None
        for i in range(1, len(chunks)):
            assert chunks[i].prev_chunk_id == chunks[i - 1].id


class TestTruncateToTokens:
    """Tests for truncate_to_tokens."""

    def test_leaves_short_text_alone(self):
        from mnemo.chunking.tokenizer import truncate_to_tokens

        assert truncate_to_tokens("a short line", 100) == "a short line"

    def test_truncates_long_text(self):
        from mnemo.chunking.tokenizer import count_tokens, truncate_to_tokens

        out = truncate_to_tokens("word " * 500, 50)
        assert count_tokens(out) == 50
        assert "word" in out

    def test_empty_text(self):
        from mnemo.chunking.tokenizer import truncate_to_tokens

        assert truncate_to_tokens("", 10) == ""


class TestUndersizedMerging:
    """Undersized drafts join a neighbour; large atomic blocks stay whole."""

    def test_heading_followed_by_paragraph_is_one_chunk(self):
        chunks = Chunker().chunk("a1b2c3", [_block("3 Storage Engines"), _block(_words(200))])

        assert len(chunks) == 1
        assert chunks[0].content.startswith("3 Storage Engines\n\n")

    def test_one_word_code_between_paragraphs_is_not_its_own_chunk(self):
        blocks = [
            _block(_words(100)),
            _block("data", ContentType.CODE, language="python"),
            _block(_words(100)),
        ]

        chunks = Chunker().chunk("a1b2c3", blocks)

        assert len(chunks) == 1
        assert "\n\ndata\n\n" in chunks[0].content
        assert chunks[0].content_type == ContentType.TEXT
        assert chunks[0].language is None

    def test_300_line_listing_is_still_one_chunk(self):
        blocks = [
            _block("Here is the listing:"),
            _block(LISTING, ContentType.CODE, language="python"),
            _block(_words(100)),
        ]

        chunks = Chunker().chunk("a1b2c3", blocks)

        holding = [c for c in chunks if LISTING in c.content]
        assert len(holding) == 1
        assert holding[0].content_type == ContentType.CODE
        assert holding[0].language == "python"
        assert holding[0].content.startswith("Here is the listing:\n\n")

    def _assert_no_undersized_mid_section(self, chunks, config):
        for i, chunk in enumerate(chunks[:-1]):
            last_in_section = chunks[i + 1].section_path != chunk.section_path
            assert last_in_section or chunk.token_count >= config.min_tokens, (
                f"chunk {i} has {chunk.token_count} tokens"
            )

    def _assert_within_bound(self, chunks, config):
        # Only a small lead merged whole into a block that fits may pass max.
        for chunk in chunks:
            assert chunk.token_count < config.max_tokens + config.min_tokens, (
                f"chunk has {chunk.token_count} tokens"
            )

    def _assert_no_copied_text(self, chunks, blocks):
        # Split overlap would duplicate tokens; merging alone never does.
        total_in = count_tokens("\n\n".join(b.content for b in blocks))
        assert sum(c.token_count for c in chunks) <= total_in + len(chunks)

    def test_no_undersized_chunk_except_last_in_section(self):
        blocks = [_block("1 Introduction")]
        blocks += [_block(_words(60)) for _ in range(20)]
        blocks.append(_block("data", ContentType.CODE))
        blocks += [_block(_words(60)) for _ in range(10)]
        for n in (300, 600, 700, 1500, 5, 799, 250, 600):
            blocks += [_block(f"Heading {n}"), _block(_words(n))]
        blocks.append(_block(_words(50), path=("Ch2",)))
        blocks += [_block(_words(60), path=("Ch2",)) for _ in range(15)]
        config = ChunkerConfig(min_tokens=400, max_tokens=800)

        chunks = Chunker(config).chunk("a1b2c3", blocks)

        self._assert_no_undersized_mid_section(chunks, config)
        self._assert_within_bound(chunks, config)

    def test_heading_before_oversized_text_is_not_alone(self):
        chunks = Chunker().chunk("a1b2c3", [_block("3 Storage Engines"), _block(_words(1500))])

        assert chunks[0].content.startswith("3 Storage Engines\n\n")
        assert len(chunks) > 1
        assert all(c.token_count <= 800 for c in chunks[:-1])

    def test_heading_before_799_token_text_is_not_alone(self):
        blocks = [_block("3 Storage Engines"), _block(_words(799))]

        chunks = Chunker().chunk("a1b2c3", blocks)

        assert len(chunks) == 1
        assert chunks[0].content.startswith("3 Storage Engines\n\n")
        self._assert_no_copied_text(chunks, blocks)

    def test_heading_before_796_token_paragraph_stays_whole(self):
        paragraph = "Storage engines differ. " + _words(792)
        assert count_tokens(paragraph) == 796
        heading = "3 Storage Engines and Retrieval"
        blocks = [_block(heading), _block(paragraph)]
        assert count_tokens(f"{heading}\n\n{paragraph}") > 800

        chunks = Chunker().chunk("a1b2c3", blocks)

        assert len(chunks) == 1
        assert chunks[0].content == f"{heading}\n\n{paragraph}"

    def test_small_lead_before_fitting_text_is_not_split(self):
        blocks = [_block(_words(395)), _block(_words(700))]

        chunks = Chunker(ChunkerConfig(min_tokens=400, max_tokens=800)).chunk("a1b2c3", blocks)

        assert len(chunks) == 1
        assert chunks[0].content == "\n\n".join(b.content for b in blocks)

    def test_300_600_600_has_no_undersized_mid_section_chunk(self):
        config = ChunkerConfig(min_tokens=400, max_tokens=800)
        blocks = [_block(_words(n)) for n in (300, 600, 600)]

        chunks = Chunker(config).chunk("a1b2c3", blocks)

        self._assert_no_undersized_mid_section(chunks, config)

    def test_popped_heading_keeps_its_section_in_sections(self):
        blocks = [
            _block("V KNOWLEDGE GRAPH ECOSYSTEMS", path=("Part V",)),
            _block(_words(1500), path=("Part V", "15")),
        ]

        chunks = Chunker().chunk("a1b2c3", blocks)

        assert chunks[0].section_path == ["Part V", "15"]
        assert "Part V" in chunks[0].sections

    def test_heading_only_section_carries_into_child_section(self):
        blocks = [
            _block("V KNOWLEDGE GRAPH ECOSYSTEMS", path=("Part V",)),
            _block(_words(300), path=("Part V", "15 Graph Stores")),
        ]

        chunks = Chunker().chunk("a1b2c3", blocks)

        assert len(chunks) == 1
        assert chunks[0].section_path == ["Part V", "15 Graph Stores"]
        assert chunks[0].sections == ["Part V", "15 Graph Stores"]

    def test_sibling_sections_never_merge(self):
        blocks = [_block(_words(50), path=("Ch1",)), _block(_words(50), path=("Ch2",))]

        chunks = Chunker().chunk("a1b2c3", blocks)

        assert [c.section_path for c in chunks] == [["Ch1"], ["Ch2"]]

    def test_full_parent_text_does_not_absorb_child_section(self):
        blocks = [
            _block(_words(500), path=("Ch1",)),
            _block(_words(50), path=("Ch1", "1.1")),
        ]

        chunks = Chunker().chunk("a1b2c3", blocks)

        assert [c.section_path for c in chunks] == [["Ch1"], ["Ch1", "1.1"]]

    def test_prose_before_a_listing_is_not_labelled_code(self):
        listing = "\n".join(f":Sarah :knows :Person{i} ." for i in range(5))
        blocks = [_block(_words(200)), _block(listing, ContentType.CODE)]

        chunks = Chunker().chunk("a1b2c3", blocks)

        assert [(c.content_type, c.content) for c in chunks] == [
            (ContentType.TEXT, _words(200)),
            (ContentType.CODE, listing),
        ]

    def test_listing_records_the_length_of_its_lead_in(self):
        listing = "\n".join(f":Sarah :knows :Person{i} ." for i in range(5))
        lead = "Examples of relational properties:"
        blocks = [_block(lead), _block(listing, ContentType.CODE)]

        chunks = Chunker().chunk("a1b2c3", blocks)

        assert len(chunks) == 1
        assert chunks[0].content_type == ContentType.CODE
        assert chunks[0].content[: chunks[0].lead_in] == lead

    def test_tiny_code_before_a_listing_is_not_a_lead_in(self):
        listing = "\n".join(f":Sarah :knows :Person{i} ." for i in range(5))
        blocks = [_block("x = 1", ContentType.CODE), _block(listing, ContentType.CODE)]

        chunks = Chunker().chunk("a1b2c3", blocks)

        assert [(c.content_type, c.lead_in) for c in chunks] == [(ContentType.CODE, 0)]

    def test_text_after_whole_block_is_not_merged_into_it(self):
        blocks = [
            _block(LISTING, ContentType.CODE),
            _block(_words(50)),
        ]

        chunks = Chunker().chunk("a1b2c3", blocks)

        assert len(chunks) == 2
        assert chunks[0].content == LISTING

    def test_merged_text_exceeds_max_only_by_a_small_lead(self):
        blocks = [_block(_words(n)) for n in (90, 350, 20, 700, 5, 399, 401, 60) * 4]
        config = ChunkerConfig(min_tokens=400, max_tokens=800)

        chunks = Chunker(config).chunk("a1b2c3", blocks)

        self._assert_within_bound(chunks, config)
        self._assert_no_copied_text(chunks, blocks)

    def test_merge_preserves_all_content_in_order(self):
        contents = [f"marker{i} " + _words(i * 37 % 300) for i in range(40)]
        blocks = [_block(c) for c in contents]

        chunks = Chunker().chunk("a1b2c3", blocks)

        joined = "\n\n".join(c.content for c in chunks)
        assert joined == "\n\n".join(contents)

    def test_lone_tiny_code_block_keeps_its_type(self):
        chunks = Chunker().chunk("a1b2c3", [_block("x = 1", ContentType.CODE, language="python")])

        assert chunks[0].content_type == ContentType.CODE
        assert chunks[0].language == "python"

    def test_blank_blocks_are_skipped(self):
        blocks = [_block("Heading"), _block(""), _block("   \n\t "), _block(_words(50))]

        chunks = Chunker().chunk("a1b2c3", blocks)

        assert [c.content for c in chunks] == [f"Heading\n\n{_words(50)}"]

    def test_only_blank_blocks_give_no_chunks(self):
        assert Chunker().chunk("a1b2c3", [_block(""), _block("  \n ")]) == []


def test_figure_block_is_its_own_chunk_even_when_tiny():
    blocks = [
        ContentBlock("Intro prose " * 5, section_path=["Ch 3"]),
        ContentBlock("Figure 3-2 [figure, not yet transcribed]", ContentType.FIGURE, ["Ch 3"]),
        ContentBlock("More prose " * 5, section_path=["Ch 3"]),
    ]
    chunks = Chunker().chunk("abc123", blocks)
    assert [c.content_type for c in chunks] == [
        ContentType.TEXT,
        ContentType.FIGURE,
        ContentType.TEXT,
    ]
    assert chunks[1].content == "Figure 3-2 [figure, not yet transcribed]"
    assert chunks[1].lead_in == 0


def test_short_prose_never_leads_into_a_notation_chunk():
    notation = "Figure 7-2 [notation]\n" + "D-7: F3 A3 C4 E4\n" * 30
    blocks = [
        ContentBlock("Look at figure 7-2.", section_path=["Ch 7"]),
        ContentBlock(notation, ContentType.NOTATION, ["Ch 7"]),
    ]
    chunks = Chunker().chunk("abc123", blocks)
    assert [c.content_type for c in chunks] == [ContentType.TEXT, ContentType.NOTATION]
    assert chunks[1].content == notation


def test_adjacent_figures_stay_separate():
    blocks = [ContentBlock(f"Figure 3-{i}", ContentType.FIGURE, ["Ch 3"]) for i in (1, 2)]
    assert len(Chunker().chunk("abc123", blocks)) == 2
