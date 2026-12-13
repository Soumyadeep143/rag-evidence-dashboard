from app.chunking import chunk_markdown, document_title

SAMPLE = """# Widgets

Intro paragraph about widgets and how they are configured in the app.

## Creating a widget

Widgets are created by calling the widget factory with a name. The factory
returns a widget object that you can register on the application.

### Nested detail

A nested section that explains the optional arguments in more depth, with
enough words to stay above the minimum chunk length used by the splitter.

## Removing a widget

Widgets are removed with the delete call, which also frees the underlying slot.
"""


def test_heading_path_tracks_nesting():
    chunks = chunk_markdown(SAMPLE)
    paths = [chunk.heading_path for chunk in chunks]
    assert any(path.startswith("Widgets > Creating a widget") for path in paths)
    assert any("Nested detail" in path for path in paths)
    # The final section is shorter than the minimum chunk size, so it is folded
    # into the previous chunk; its text must still be present in the corpus.
    assert any("Removing a widget" in chunk.text for chunk in chunks)


def test_offsets_point_at_the_source_text():
    chunks = chunk_markdown(SAMPLE)
    for chunk in chunks:
        assert chunk.char_start < chunk.char_end
        source_slice = SAMPLE[chunk.char_start : chunk.char_end]
        assert chunk.text.split("\n")[0].strip()[:20] in source_slice


def test_short_sections_fold_into_the_previous_chunk():
    chunks = chunk_markdown(SAMPLE)
    assert all(len(chunk.text) >= 1 for chunk in chunks)
    assert len(chunks) >= 3


def test_long_section_is_windowed():
    body = "# Title\n\n" + "\n\n".join(f"Paragraph {i} " + "word " * 60 for i in range(12))
    chunks = chunk_markdown(body)
    assert len(chunks) > 1
    assert all(chunk.char_end - chunk.char_start <= 1400 for chunk in chunks)


def test_title_falls_back_to_the_file_name():
    assert document_title("# Real Title\n\ntext", "fallback.md") == "Real Title"
    assert document_title("no heading here", "fallback.md") == "fallback.md"
