"""reader-engine: a generic feed reader that emits preserved-item folders.

The public interface is the preserved-item contract (see CONTRACT.md), not this
package's Python API. The engine reads a source registry (sources.toml), polls
RSS/Atom feeds, index/archive pages (scrape + diff), and single-URL captures,
and writes one well-formed item folder per new post.
"""

__version__ = "0.1.0"
SCHEMA = "reader-engine/preserved-item@1"
