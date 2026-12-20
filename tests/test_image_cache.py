import hashlib
import os
import tempfile
import unittest
from pathlib import Path

from efb_qq_plugin_go_cqhttp.image_cache import ImageCacheIndex, md5_of_file


class ImageCacheIndexTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "cache"
        self.root.mkdir()
        self.db = Path(self.tmp.name) / "index.sqlite3"
        self.index = ImageCacheIndex(
            self.db, roots=(str(self.root),), seed_tsv=None, seed_manifest=None, refresh_seconds=999
        )

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        return path, hashlib.md5(data).hexdigest()

    def test_scan_indexes_content_and_skips_unchanged_files(self):
        path_a, md5_a = self.write("a.cache", b"jpeg-a" * 10)
        path_b, md5_b = self.write("b.cache", b"jpeg-b" * 10)

        first = self.index.scan()
        self.assertEqual((first["files"], first["hashed"], first["removed"]), (2, 2, 0))
        self.assertEqual(self.index.lookup(md5_a), [str(path_a)])

        second = self.index.scan()
        self.assertEqual((second["files"], second["hashed"], second["skipped"]), (2, 0, 2))
        self.assertEqual(self.index.lookup(md5_b), [str(path_b)])

    def test_changed_file_is_rehashed_and_old_key_is_gone(self):
        path, old_md5 = self.write("x.cache", b"old content")
        self.index.scan()

        path.write_bytes(b"new content")
        self.index.scan()

        self.assertEqual(self.index.lookup(old_md5), [])
        self.assertEqual(self.index.lookup(hashlib.md5(b"new content").hexdigest()), [str(path)])

    def test_deleted_file_is_pruned(self):
        path, md5 = self.write("gone.cache", b"gone")
        self.index.scan()
        self.assertEqual(len(self.index.lookup(md5)), 1)

        os.unlink(path)
        result = self.index.scan()

        self.assertEqual(result["removed"], 1)
        self.assertEqual(self.index.lookup(md5), [])

    def test_read_verifies_content_and_drops_a_stale_row(self):
        path, md5 = self.write("stale.cache", b"good bytes")
        self.index.scan()

        path.write_bytes(b"other bytes")  # same size is not needed; lookup still re-reads
        handle = self.index.read(md5)

        self.assertIsNone(handle)
        self.assertEqual(self.index.lookup(md5), [])

    def test_read_copies_the_matching_file(self):
        path, md5 = self.write("hit.cache", b"\xff\xd8\xff" + b"payload")
        self.index.scan()

        handle = self.index.read(md5)
        self.assertIsNotNone(handle)
        self.assertEqual(handle.read(), b"\xff\xd8\xff" + b"payload")
        self.assertEqual(handle.downloaded_url, str(path))
        handle.close()

    def test_read_honours_the_size_ceiling(self):
        path, md5 = self.write("big.cache", b"x" * 100)
        self.index.scan()

        self.assertIsNone(self.index.read(md5, max_bytes=99))

    def test_metadata_files_are_not_indexed(self):
        (self.root / "README.md").write_text("not an image")
        (self.root / "MANIFEST.csv").write_text("hash,bytes,local_path\n")
        self.index.scan()

        self.assertEqual(self.index.stats()["rows"], 0)

    def test_zero_byte_and_invalid_md5_are_ignored(self):
        (self.root / "empty.cache").write_bytes(b"")
        self.index.scan()

        self.assertEqual(self.index.stats()["rows"], 0)
        self.assertEqual(self.index.lookup("not-an-md5"), [])

    def test_seed_uses_the_tsv_without_hashing(self):
        path, md5 = self.write("seed.cache", b"seed content")
        tsv = Path(self.tmp.name) / "cache.tsv"
        tsv.write_text("%s\t%d\tseed.cache\n" % (md5, path.stat().st_size))

        seeded = ImageCacheIndex(
            self.db, roots=(str(self.root),), seed_tsv=str(tsv), seed_root=str(self.root), seed_manifest=None
        )
        self.assertEqual(seeded.seed(), 1)
        self.assertEqual(seeded.lookup(md5), [str(path)])
        self.assertEqual(seeded.seed(), 0)  # unchanged TSV is not replayed

        handle = seeded.read(md5)
        self.assertEqual(handle.read(), b"seed content")
        handle.close()

    def test_seed_ignores_a_missing_or_size_changed_file(self):
        _, md5 = self.write("seed.cache", b"seed content")
        tsv = Path(self.tmp.name) / "cache.tsv"
        tsv.write_text("%s\t%d\tseed.cache\n" % (md5, 5))

        index = ImageCacheIndex(
            self.db, roots=(str(self.root),), seed_tsv=str(tsv), seed_root=str(self.root), seed_manifest=None
        )
        self.assertEqual(index.seed(), 0)

    def test_manifest_seed_adds_stable35_files_without_hashing(self):
        stable = Path(self.tmp.name) / "b-stores" / "stable35"
        stable.mkdir(parents=True)
        body = b"stable image"
        digest = hashlib.md5(body).hexdigest()
        (stable / digest).write_bytes(body)
        manifest = stable / "MANIFEST.csv"
        manifest.write_text(
            "hash,bytes,local_path,sid\n%s,%d,stable35/%s,%s\n"
            % (digest, len(body), digest, "885268942_270891831")
        )

        index = ImageCacheIndex(
            self.db,
            roots=(str(stable),),
            seed_tsv=None,
            seed_manifest=str(manifest),
            seed_manifest_base=str(stable.parent),
        )
        self.assertEqual(index.seed(), 1)
        self.assertEqual(index.lookup(digest), [str(stable / digest)])
        self.assertEqual(index.seed(), 0)

        handle = index.read(digest)
        self.assertEqual(handle.read(), body)
        handle.close()

    def test_manifest_seed_skips_wrong_size(self):
        stable = Path(self.tmp.name) / "b-stores" / "stable35"
        stable.mkdir(parents=True)
        body = b"stable image"
        digest = hashlib.md5(body).hexdigest()
        (stable / digest).write_bytes(body)
        manifest = stable / "MANIFEST.csv"
        manifest.write_text("hash,bytes,local_path\n%s,%d,stable35/%s\n" % (digest, len(body) + 1, digest))

        index = ImageCacheIndex(
            self.db,
            roots=(str(stable),),
            seed_tsv=None,
            seed_manifest=str(manifest),
            seed_manifest_base=str(stable.parent),
        )
        self.assertEqual(index.seed(), 0)

    def test_stats_counts_rows_and_content_bytes(self):
        self.write("one.cache", b"12345")
        self.write("two.cache", b"12345")
        self.index.scan()

        stats = self.index.stats()
        self.assertEqual(stats["rows"], 2)
        self.assertEqual(stats["md5s"], 1)
        self.assertEqual(stats["content_bytes"], 10)
        self.assertGreater(stats["db_bytes"], 0)

    def test_md5_of_file_streams_the_content(self):
        path, md5 = self.write("stream.cache", b"streamed")
        self.assertEqual(md5_of_file(path), md5)
