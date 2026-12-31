from lab.dataset import generate


def test_same_seed_same_data():
    a, b = generate(100, 20, 300, 300), generate(100, 20, 300, 300)
    for name, frame in a.tables().items():
        assert frame.equals(b.tables()[name])


def test_references_exist():
    s = generate(100, 20, 300, 300)
    assert set(s.orders.customer_id) <= set(s.customers.customer_id)
    assert set(s.order_items.book_id) <= set(s.books.book_id)
    assert set(s.book_authors.author_id) <= set(s.authors.author_id)


def test_keys_are_unique():
    s = generate()
    assert s.customers.email.is_unique and s.books.isbn.is_unique and s.books.title.is_unique
    assert not s.order_items.duplicated(["order_id", "book_id"]).any()
