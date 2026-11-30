"""OpenAI embeddings and private pgvector retrieval with explicit atomic ingestion."""

from copy import deepcopy
import hashlib
import json
import math
import os
from threading import Lock
import uuid

from cachetools import TTLCache
from openai import OpenAI, OpenAIError
from psycopg.types.json import Jsonb

from app.services import financial_store as store

DIMENSIONS = 1536
FORMAT_VERSION = 'title-topic-excerpt-chunk900-overlap100-v1'
_query_cache = TTLCache(maxsize=256, ttl=3600)
_cache_lock = Lock()


class MethodologyVectorUnavailable(Exception):
    """Public errors never disclose keys, request headers or connection strings."""


def embedding_model():
    """Use one configured model for both documents and queries."""

    # 1. Read the configured model shared by document and query embeddings.
    model = os.getenv('METHODOLOGY_EMBEDDING_MODEL', 'text-embedding-3-small')

    # 2. Reject models outside the supported embedding recipe.
    if model not in ('text-embedding-3-small', 'text-embedding-3-large'):
        raise MethodologyVectorUnavailable('Unsupported methodology embedding model.')
    return model


def vector_literal(values):
    """Validate dimensionality, finiteness and nonzero length before PostgreSQL."""

    # 1. Require a list with the database vector dimension.
    if not isinstance(values, list) or len(values) != DIMENSIONS:
        raise MethodologyVectorUnavailable('Invalid methodology embedding dimensions.')

    # 2. Validate numeric components and accumulate the squared norm.
    length = 0.0
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise MethodologyVectorUnavailable('Invalid methodology embedding values.')
        length += value * value

    # 3. Reject zero or nonfinite norms before serializing for pgvector.
    if length == 0 or not math.isfinite(length):
        raise MethodologyVectorUnavailable('Invalid methodology embedding norm.')

    # 4. Produce a finite JSON vector literal for a bound SQL parameter.
    return json.dumps(values, allow_nan=False, separators=(',', ':'))


def embed_texts(texts, model):
    """Generate bounded batches and validate the response order explicitly."""

    # 1. Require credentials before opening the embedding client.
    if not os.getenv('OPENAI_API_KEY'):
        raise MethodologyVectorUnavailable('OPENAI_API_KEY is not configured for embeddings.')

    # 2. Create a bounded-time client and process batches of at most 32 texts.
    vectors = []
    try:
        with OpenAI(timeout=20, max_retries=1) as client:
            for offset in range(0, len(texts), 32):

                # 2.1 Encode this batch with the shared model and explicit dimensions.
                batch = texts[offset:offset + 32]
                response = client.embeddings.create(
                    model=model, dimensions=DIMENSIONS, input=batch, encoding_format='float')

                # 2.2 Verify the returned model and batch size.
                if response.model != model or len(response.data) != len(batch):
                    raise MethodologyVectorUnavailable('Embedding response model or count mismatch.')

                # 2.3 Restore input order and validate every vector before collecting it.
                ordered = sorted(response.data, key=lambda item: item.index)
                for index, item in enumerate(ordered):
                    if item.index != index:
                        raise MethodologyVectorUnavailable('Embedding response order mismatch.')
                    vector_literal(item.embedding)
                    vectors.append(item.embedding)

    # 3. Expose a sanitized service failure instead of SDK request details.
    except OpenAIError:
        raise MethodologyVectorUnavailable('Methodology embedding service is unavailable.') from None

    # 4. Return vectors in the same order as the supplied texts.
    return vectors


def load_passages():
    """Verify exact source spans and fingerprint the corpus plus embedding recipe."""
    from app.services import methodology_service as source


    # 1. Read the versioned corpus without downloading source documents.
    payload = source.CORPUS_PATH.read_bytes()
    # Keep the original Windows-import hash stable on Linux checkouts too.
    # Only physical JSON line endings change; document content is still verified below.
    fingerprint_payload = payload.replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
    corpus_hash = hashlib.sha256(fingerprint_payload).hexdigest()

    # 2. Decode the corpus and reject unsupported or empty content.
    corpus = json.loads(payload)
    if corpus.get('schema_version') != 1 or not corpus.get('documents'):
        raise MethodologyVectorUnavailable('Unsupported or empty methodology corpus.')

    # 3. Bind the corpus version to the model, dimensions and chunking recipe.
    model = embedding_model()
    fingerprint = hashlib.sha256(
        (corpus_hash + ':' + model + ':' + str(DIMENSIONS) + ':' + FORMAT_VERSION).encode()).hexdigest()

    # 4. Track prepared passages and enforce unique passage identifiers.
    passages = []
    seen = set()
    for document in corpus['documents']:

        # 4.1 Verify each document checksum before splitting its text.
        content = document['content']
        if not content or hashlib.sha256(content.encode()).hexdigest() != document['content_sha256']:
            raise MethodologyVectorUnavailable('Methodology document checksum mismatch.')

        # 4.2 Split exact source spans and copy citation metadata to each chunk.
        for index, (start, end, excerpt) in enumerate(source._chunks(content)):
            metadata = {}
            for key in ('title', 'url', 'publisher', 'retrieved_at', 'publication_date',
                        'source_kind', 'content_sha256', 'extraction_method', 'source_page'):
                metadata[key] = document.get(key)

            # 4.3 Create a unique chunk identifier and preserve source offsets.
            passage_id = document['id'] + ':' + str(index)
            if passage_id in seen:
                raise MethodologyVectorUnavailable('Duplicate methodology passage ID.')
            seen.add(passage_id)
            metadata['passage_id'] = passage_id
            metadata['start_offset'] = start
            metadata['end_offset'] = end

            # 4.4 Build the embedding input and its reuse key without rewriting the excerpt.
            text = document['title'] + '\n' + document['topic'] + '\n' + excerpt
            passages.append({'passage_id': passage_id, 'excerpt': excerpt, 'metadata': metadata,
                             'embedding_input': text,
                             'input_hash': hashlib.sha256(text.encode()).hexdigest()})

    # 5. Return the prepared version and passages for ingestion or retrieval.
    return {'corpus_hash': corpus_hash, 'fingerprint': fingerprint,
            'model': model, 'passages': passages}


def initialize_schema():
    """Explicit migration only; runtime retrieval never creates tables or vectors."""

    # 1. Locate the explicit pgvector schema migration.
    path = store.ROOT / 'supabase/migrations/202610280001_methodology_vectors.sql'

    # 2. Apply the migration in a database transaction.
    with store.connect() as connection:
        connection.execute(path.read_text(encoding='utf-8'))


def active_snapshot(fingerprint):
    """Reject stale corpora or mismatched embedding models before API calls."""

    # 1. Read the active corpus only when its fingerprint matches the caller.
    rows = store._read('''SELECT c.id::text, c.passage_count
        FROM hospital_data.methodology_active a
        JOIN hospital_data.methodology_corpora c ON c.id=a.corpus_id
        WHERE a.name='methodology' AND c.fingerprint=%s''', (fingerprint,))

    # 2. Return its identifier and count, or signal a missing matching version.
    if rows:
        return rows[0]
    return None


def import_vectors(init_db=False):
    """Reuse embeddings and publish a complete version atomically after validation."""

    # 1. Validate local passages and optionally initialize database tables.
    prepared = load_passages()
    if init_db:
        initialize_schema()

    # 2. Skip ingestion when this exact version is already active.
    existing = active_snapshot(prepared['fingerprint'])
    if existing:
        return {'status': 'unchanged', 'passage_count': existing[1], 'embedding_requests_needed': 0}

    # Cache by embedding input/model; changed metadata does not require re-embedding.
    cached_rows = store._read('''SELECT p.embedding_input_sha256, p.embedding::text
        FROM hospital_data.methodology_passages p
        JOIN hospital_data.methodology_corpora c ON c.id=p.corpus_id
        WHERE c.embedding_model=%s AND c.embedding_dimensions=%s''',
        (prepared['model'], DIMENSIONS))

    # 3. Validate reusable vectors from the same model and dimensions.
    cached = {}
    for digest, literal in cached_rows:
        values = json.loads(literal)
        vector_literal(values)
        cached[digest] = values

    # 4. Collect unique embedding inputs that are absent from prior imports.
    missing_texts = []
    missing_hashes = []
    for passage in prepared['passages']:
        digest = passage['input_hash']
        if digest not in cached and digest not in missing_hashes:
            missing_hashes.append(digest)
            missing_texts.append(passage['embedding_input'])

    # 5. Encode only missing inputs before starting the publish transaction.
    if missing_texts:
        generated = embed_texts(missing_texts, prepared['model'])
        for digest, vector in zip(missing_hashes, generated):
            cached[digest] = vector

    # Rows, audit metadata and active pointer commit together; failures retain old data.
    corpus_id = uuid.uuid4()
    with store.connect() as connection:
        with connection.cursor() as cursor:

            # 6.1 Bound database execution time and serialize corpus publication.
            cursor.execute("SET LOCAL statement_timeout = '30s'")
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('methodology-vectors'))")

            # 6.2 Insert version metadata, or reuse an existing identical corpus.
            cursor.execute('''INSERT INTO hospital_data.methodology_corpora
                (id, fingerprint, corpus_sha256, embedding_model, embedding_dimensions, passage_count)
                VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(fingerprint) DO NOTHING RETURNING id''',
                (corpus_id, prepared['fingerprint'], prepared['corpus_hash'],
                 prepared['model'], DIMENSIONS, len(prepared['passages'])))
            inserted = cursor.fetchone()

            # 6.3 Write excerpts, provenance and vectors only for a newly inserted corpus.
            if inserted:
                for passage in prepared['passages']:
                    cursor.execute('''INSERT INTO hospital_data.methodology_passages
                        (corpus_id, passage_id, excerpt, source_metadata, embedding_input_sha256, embedding)
                        VALUES (%s,%s,%s,%s,%s,%s::extensions.vector)''',
                        (corpus_id, passage['passage_id'], passage['excerpt'], Jsonb(passage['metadata']),
                         passage['input_hash'], vector_literal(cached[passage['input_hash']])))

            # 6.4 Resolve an existing version identifier without duplicating its passages.
            else:
                cursor.execute('SELECT id FROM hospital_data.methodology_corpora WHERE fingerprint=%s',
                               (prepared['fingerprint'],))
                corpus_id = cursor.fetchone()[0]

            # 6.5 Verify completeness before making the corpus active.
            cursor.execute('SELECT count(*) FROM hospital_data.methodology_passages WHERE corpus_id=%s',
                           (corpus_id,))
            if cursor.fetchone()[0] != len(prepared['passages']):
                raise MethodologyVectorUnavailable('Methodology passage count mismatch.')

            # 6.6 Publish the active pointer in the same transaction as the corpus rows.
            cursor.execute('''INSERT INTO hospital_data.methodology_active(name,corpus_id)
                VALUES ('methodology',%s) ON CONFLICT(name) DO UPDATE SET corpus_id=EXCLUDED.corpus_id''',
                (corpus_id,))

    # 7. Report the published size and number of newly embedded passages.
    return {'status': 'complete', 'passage_count': len(prepared['passages']),
            'newly_embedded_passages': len(missing_texts), 'model': prepared['model'],
            'dimensions': DIMENSIONS}


def retrieve_vectors(query, limit=3):
    """Query exact cosine neighbors over the active corpus, with a minimum score."""

    # 1. Validate the local corpus and require a matching active database version.
    prepared = load_passages()
    snapshot = active_snapshot(prepared['fingerprint'])
    if snapshot is None:
        raise MethodologyVectorUnavailable('Methodology vectors are missing or stale; run the vector import job.')

    # 2. Validate the configured similarity cutoff; it is not factual confidence.
    threshold = float(os.getenv('METHODOLOGY_MIN_SIMILARITY', '0.30'))
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise MethodologyVectorUnavailable('Invalid methodology similarity threshold.')

    # 3. Reuse a request-text embedding from the process-local TTL cache.
    key = (prepared['model'], query)
    with _cache_lock:
        vector = _query_cache.get(key)

    # 3.1 Encode uncached queries and store their vector under the same lock.
    if vector is None:
        vector = embed_texts([query], prepared['model'])[0]
        with _cache_lock:
            _query_cache[key] = vector

    # 4. Rank exact cosine neighbors within the active corpus using bound parameters.
    literal = vector_literal(vector)
    rows = store._read('''SELECT excerpt, source_metadata,
        1 - (embedding OPERATOR(extensions.<=>) %s::extensions.vector) AS similarity
        FROM hospital_data.methodology_passages WHERE corpus_id=%s
        ORDER BY embedding OPERATOR(extensions.<=>) %s::extensions.vector, passage_id
        LIMIT %s''', (literal, snapshot[0], literal, limit))

    # 5. Build a local passage lookup for exact provenance checks.
    passages = []
    expected_passages = {}
    for passage in prepared['passages']:
        expected_passages[passage['passage_id']] = passage

    # 6. Filter weak matches and reject altered excerpts or metadata.
    for excerpt, metadata, similarity in rows:
        if similarity is None or not math.isfinite(similarity) or similarity < threshold:
            continue
        expected = expected_passages.get(metadata.get('passage_id'))
        if expected is None or excerpt != expected['excerpt'] or metadata != expected['metadata']:
            raise MethodologyVectorUnavailable('Stored methodology passage provenance mismatch.')

        # 6.1 Copy verified citation metadata and attach the excerpt and score.
        passage = deepcopy(metadata)
        passage['excerpt'] = excerpt
        passage['similarity'] = float(similarity)
        passages.append(passage)

    # 7. Return bounded evidence and limitations for Agent generation.
    return {'report_kind': 'methodology_retrieval', 'available': True,
            'retrieval_method': 'OpenAI embeddings / PostgreSQL pgvector cosine similarity',
            'embedding_model': prepared['model'], 'embedding_dimensions': DIMENSIONS,
            'corpus_fingerprint': prepared['fingerprint'], 'min_similarity': threshold,
            'has_matches': bool(passages), 'passages': passages,
            'limitations': ['Similarity is not factual confidence or proof that a passage supports the claim.',
                           'Versioned source snapshots; retrieval dates are not publication dates.',
                           'Use structured tools for hospital identities and numeric observations.']}
