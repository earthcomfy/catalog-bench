CREATE TABLE public.source (id bigint PRIMARY KEY, doc jsonb NOT NULL);

INSERT INTO public.source
WITH hashes AS MATERIALIZED (
    SELECT id, decode(md5('92717:' || id::text), 'hex') AS h
    FROM generate_series(1::bigint, 1000128::bigint) AS g(id)
), draws AS (
    SELECT id, get_byte(h,0) AS b0, get_byte(h,1) AS b1, get_byte(h,2) AS b2, get_byte(h,3) AS b3, get_byte(h,4) AS b4, get_byte(h,5) AS b5, get_byte(h,6) AS b6, get_byte(h,7) AS b7, get_byte(h,8) AS b8, get_byte(h,9) AS b9, get_byte(h,10) AS b10, get_byte(h,11) AS b11, get_byte(h,12) AS b12, get_byte(h,13) AS b13, get_byte(h,14) AS b14, get_byte(h,15) AS b15 FROM hashes
), catalog AS (
    SELECT *,
        CASE WHEN b0<108 THEN 'apparel' WHEN b0<180 THEN 'electronics'
             WHEN b0<231 THEN 'home' ELSE 'sports' END AS category,
        1+(256*b1+b2) % CASE WHEN b3<51 THEN 16 ELSE 4096 END AS brand,
        (256*b4+b5) AS cents, b6 AS x, b7 AS y,
        CASE WHEN b8<26 THEN 0 WHEN b8<51 THEN 3 WHEN b8<103 THEN 6
             WHEN b8<192 THEN 12 WHEN b8<230 THEN 24 WHEN b8<243 THEN 36
             WHEN b8<251 THEN 48 ELSE 60 END AS months
    FROM draws
)
SELECT id, jsonb_build_object(
    'category', category, 'brand', brand,
    'title', (ARRAY['Classic','Studio','Everyday','Pro','Light','Essential'])[1+b9%6]
        || ' ' || CASE category WHEN 'apparel' THEN 'shirt' WHEN 'electronics' THEN 'adapter'
             WHEN 'home' THEN 'shelf' ELSE 'pack' END || ' ' || id::text,
    'price', 500+(cents * CASE category WHEN 'apparel' THEN 15000 WHEN 'electronics'
             THEN 99000 WHEN 'home' THEN 50000 ELSE 29000 END::bigint / 65536)::integer,
    'stock', CASE WHEN b10<26 THEN 0 ELSE 1+(256*b11+b12)%499 END,
    'attrs', jsonb_build_object(
        'reviews', (b13*b13)/16, 'warranty', jsonb_build_object('months',months),
        'description', CASE WHEN id%64=0 THEN
            (SELECT string_agg(md5('92717:' || id || ':' || part), '' ORDER BY part)
             FROM generate_series(1,128+b15%65) AS p(part))
        ELSE repeat('Product details and care. ',1+b15%5) END)
    || CASE category
        WHEN 'apparel' THEN jsonb_build_object('size', (ARRAY['XS','S','M','L','XL','XXL'])[1+x%6], 'fabric', (ARRAY['cotton','polyester','wool','linen'])[1+y%4])
        WHEN 'electronics' THEN jsonb_build_object('watts', (ARRAY[5,10,20,45,65,90,120,240])[1+x%8], 'connector', (ARRAY['USB-C','USB-A','barrel'])[1+y%3])
        WHEN 'home' THEN jsonb_build_object('width_mm', 150+5*(x%201), 'finish', (ARRAY['oak','matte','gloss','stone','walnut'])[1+y%5])
        WHEN 'sports' THEN jsonb_build_object('weight_g', 50+10*x, 'activity', (ARRAY['cycling','running','climbing','hiking'])[1+y%4])
       END
    || CASE WHEN b14<154 THEN '{}'::jsonb WHEN b14<167 THEN '{"note":null}'::jsonb
            ELSE jsonb_build_object('note', (ARRAY['clearance','new','online only'])[1+b14%3]) END
) FROM catalog ORDER BY id;

VACUUM (ANALYZE) public.source;

CREATE SCHEMA rel;

CREATE TABLE rel.products (
    id bigint PRIMARY KEY CHECK (id > 0),
    category text NOT NULL CHECK (category IN ('apparel','electronics','home','sports')),
    brand integer NOT NULL CHECK (brand >= 0),
    title text NOT NULL,
    price integer NOT NULL CHECK (price >= 0),
    stock integer NOT NULL CHECK (stock >= 0),
    months integer NOT NULL CHECK (months >= 0),
    reviews integer NOT NULL CHECK (reviews >= 0),
    note text, note_present boolean NOT NULL CHECK (note_present OR note IS NULL),
    description text NOT NULL
);

CREATE TABLE rel.apparel (id bigint PRIMARY KEY, size text NOT NULL, fabric text NOT NULL);

CREATE TABLE rel.electronics (id bigint PRIMARY KEY, watts integer NOT NULL, connector text NOT NULL);

CREATE TABLE rel.home (id bigint PRIMARY KEY, width_mm integer NOT NULL, finish text NOT NULL);

CREATE TABLE rel.sports (id bigint PRIMARY KEY, weight_g integer NOT NULL, activity text NOT NULL);

INSERT INTO rel.products SELECT id, doc->>'category', (doc->>'brand')::integer, doc->>'title',
    (doc->>'price')::integer, (doc->>'stock')::integer,
    (doc#>>'{attrs,warranty,months}')::integer, (doc#>>'{attrs,reviews}')::integer,
    doc#>>'{attrs,note}', jsonb_exists(doc->'attrs','note'), doc#>>'{attrs,description}' FROM public.source WHERE id <= 1000000 ORDER BY id;

INSERT INTO rel.apparel SELECT id, (doc#>>'{attrs,size}')::text, (doc#>>'{attrs,fabric}')::text FROM public.source
    WHERE doc->>'category' = 'apparel' AND id <= 1000000 ORDER BY id;

ALTER TABLE rel.apparel ADD FOREIGN KEY (id) REFERENCES rel.products;

VACUUM (ANALYZE) rel.apparel;

INSERT INTO rel.electronics SELECT id, (doc#>>'{attrs,watts}')::integer, (doc#>>'{attrs,connector}')::text FROM public.source
    WHERE doc->>'category' = 'electronics' AND id <= 1000000 ORDER BY id;

ALTER TABLE rel.electronics ADD FOREIGN KEY (id) REFERENCES rel.products;

VACUUM (ANALYZE) rel.electronics;

INSERT INTO rel.home SELECT id, (doc#>>'{attrs,width_mm}')::integer, (doc#>>'{attrs,finish}')::text FROM public.source
    WHERE doc->>'category' = 'home' AND id <= 1000000 ORDER BY id;

ALTER TABLE rel.home ADD FOREIGN KEY (id) REFERENCES rel.products;

VACUUM (ANALYZE) rel.home;

INSERT INTO rel.sports SELECT id, (doc#>>'{attrs,weight_g}')::integer, (doc#>>'{attrs,activity}')::text FROM public.source
    WHERE doc->>'category' = 'sports' AND id <= 1000000 ORDER BY id;

ALTER TABLE rel.sports ADD FOREIGN KEY (id) REFERENCES rel.products;

VACUUM (ANALYZE) rel.sports;

CREATE VIEW rel.canonical AS SELECT id, jsonb_build_object(
    'category', category, 'brand', brand, 'title', title, 'price', price, 'stock', stock,
    'attrs', jsonb_build_object('warranty',jsonb_build_object('months',months),
             'reviews',reviews,'description',description)
    || CASE WHEN note_present THEN jsonb_build_object('note',note) ELSE '{}'::jsonb END
    || CASE category
        WHEN 'apparel' THEN jsonb_build_object('size', apparel.size, 'fabric', apparel.fabric)
        WHEN 'electronics' THEN jsonb_build_object('watts', electronics.watts, 'connector', electronics.connector)
        WHEN 'home' THEN jsonb_build_object('width_mm', home.width_mm, 'finish', home.finish)
        WHEN 'sports' THEN jsonb_build_object('weight_g', sports.weight_g, 'activity', sports.activity)
       END) AS doc FROM rel.products
LEFT JOIN rel.apparel USING (id)
LEFT JOIN rel.electronics USING (id)
LEFT JOIN rel.home USING (id)
LEFT JOIN rel.sports USING (id);

CREATE VIEW rel.directed AS SELECT id, jsonb_build_object(
    'category', category, 'brand', brand, 'title', title, 'price', price, 'stock', stock,
    'attrs', jsonb_build_object('warranty',jsonb_build_object('months',months),
             'reviews',reviews,'description',description)
    || CASE WHEN note_present THEN jsonb_build_object('note',note) ELSE '{}'::jsonb END
    || CASE category
        WHEN 'apparel' THEN (SELECT jsonb_build_object('size', apparel.size, 'fabric', apparel.fabric) FROM rel.apparel WHERE apparel.id = products.id)
        WHEN 'electronics' THEN (SELECT jsonb_build_object('watts', electronics.watts, 'connector', electronics.connector) FROM rel.electronics WHERE electronics.id = products.id)
        WHEN 'home' THEN (SELECT jsonb_build_object('width_mm', home.width_mm, 'finish', home.finish) FROM rel.home WHERE home.id = products.id)
        WHEN 'sports' THEN (SELECT jsonb_build_object('weight_g', sports.weight_g, 'activity', sports.activity) FROM rel.sports WHERE sports.id = products.id)
       END) AS doc FROM rel.products;

CREATE INDEX brand_idx ON rel.products (brand);

CREATE INDEX price_idx ON rel.products (price);

CREATE INDEX category_idx ON rel.products (category);

CREATE INDEX warranty_idx ON rel.products (category, months);

VACUUM (ANALYZE) rel.products;

CREATE SCHEMA plain;

CREATE TABLE plain.products (
    id bigint PRIMARY KEY CHECK (id > 0),
    doc jsonb NOT NULL CHECK ((doc @@ 'strict $.category.type() == "string" &&
    $.brand.type() == "number" &&
    $.brand >= 0 &&
    $.brand <= 2147483647 &&
    $.brand.floor() == $.brand &&
    $.title.type() == "string" &&
    $.price.type() == "number" &&
    $.price >= 0 &&
    $.price <= 2147483647 &&
    $.price.floor() == $.price &&
    $.stock.type() == "number" &&
    $.stock >= 0 &&
    $.stock <= 2147483647 &&
    $.stock.floor() == $.stock &&
    $.attrs.reviews.type() == "number" &&
    $.attrs.reviews >= 0 &&
    $.attrs.reviews <= 2147483647 &&
    $.attrs.reviews.floor() == $.attrs.reviews &&
    $.attrs.description.type() == "string" &&
    $.attrs.warranty.months.type() == "number" &&
    $.attrs.warranty.months >= 0 &&
    $.attrs.warranty.months <= 2147483647 &&
    $.attrs.warranty.months.floor() == $.attrs.warranty.months') IS TRUE),
    CHECK (doc->>'category' IN ('apparel','electronics','home','sports')),
    CHECK (jsonb_typeof(doc#>'{attrs,note}') IN ('null','string'))
);

INSERT INTO plain.products SELECT id, doc FROM public.source WHERE id <= 1000000 ORDER BY id;

CREATE VIEW plain.canonical AS SELECT id, doc FROM plain.products;

VACUUM (ANALYZE) plain.products;

CREATE SCHEMA gin;

CREATE TABLE gin.products (
    id bigint PRIMARY KEY CHECK (id > 0),
    doc jsonb NOT NULL CHECK ((doc @@ 'strict $.category.type() == "string" &&
    $.brand.type() == "number" &&
    $.brand >= 0 &&
    $.brand <= 2147483647 &&
    $.brand.floor() == $.brand &&
    $.title.type() == "string" &&
    $.price.type() == "number" &&
    $.price >= 0 &&
    $.price <= 2147483647 &&
    $.price.floor() == $.price &&
    $.stock.type() == "number" &&
    $.stock >= 0 &&
    $.stock <= 2147483647 &&
    $.stock.floor() == $.stock &&
    $.attrs.reviews.type() == "number" &&
    $.attrs.reviews >= 0 &&
    $.attrs.reviews <= 2147483647 &&
    $.attrs.reviews.floor() == $.attrs.reviews &&
    $.attrs.description.type() == "string" &&
    $.attrs.warranty.months.type() == "number" &&
    $.attrs.warranty.months >= 0 &&
    $.attrs.warranty.months <= 2147483647 &&
    $.attrs.warranty.months.floor() == $.attrs.warranty.months') IS TRUE),
    CHECK (doc->>'category' IN ('apparel','electronics','home','sports')),
    CHECK (jsonb_typeof(doc#>'{attrs,note}') IN ('null','string'))
);

INSERT INTO gin.products SELECT id, doc FROM public.source WHERE id <= 1000000 ORDER BY id;

CREATE VIEW gin.canonical AS SELECT id, doc FROM gin.products;

CREATE INDEX document_idx ON gin.products USING gin (doc jsonb_path_ops);

VACUUM (ANALYZE) gin.products;

CREATE SCHEMA expr;

CREATE TABLE expr.products (
    id bigint PRIMARY KEY CHECK (id > 0),
    doc jsonb NOT NULL CHECK ((doc @@ 'strict $.category.type() == "string" &&
    $.brand.type() == "number" &&
    $.brand >= 0 &&
    $.brand <= 2147483647 &&
    $.brand.floor() == $.brand &&
    $.title.type() == "string" &&
    $.price.type() == "number" &&
    $.price >= 0 &&
    $.price <= 2147483647 &&
    $.price.floor() == $.price &&
    $.stock.type() == "number" &&
    $.stock >= 0 &&
    $.stock <= 2147483647 &&
    $.stock.floor() == $.stock &&
    $.attrs.reviews.type() == "number" &&
    $.attrs.reviews >= 0 &&
    $.attrs.reviews <= 2147483647 &&
    $.attrs.reviews.floor() == $.attrs.reviews &&
    $.attrs.description.type() == "string" &&
    $.attrs.warranty.months.type() == "number" &&
    $.attrs.warranty.months >= 0 &&
    $.attrs.warranty.months <= 2147483647 &&
    $.attrs.warranty.months.floor() == $.attrs.warranty.months') IS TRUE),
    CHECK (doc->>'category' IN ('apparel','electronics','home','sports')),
    CHECK (jsonb_typeof(doc#>'{attrs,note}') IN ('null','string'))
);

INSERT INTO expr.products SELECT id, doc FROM public.source WHERE id <= 1000000 ORDER BY id;

CREATE VIEW expr.canonical AS SELECT id, doc FROM expr.products;

CREATE INDEX brand_idx ON expr.products (((doc->>'brand')::integer));

CREATE INDEX price_idx ON expr.products (((doc->>'price')::integer));

CREATE INDEX category_idx ON expr.products ((doc->>'category'));

CREATE INDEX warranty_idx ON expr.products ((doc->>'category'), ((doc#>>'{attrs,warranty,months}')::integer));

VACUUM (ANALYZE) expr.products;

CREATE SCHEMA hybrid;

CREATE TABLE hybrid.products (
    id bigint PRIMARY KEY CHECK (id > 0),
    category text NOT NULL CHECK (category IN ('apparel','electronics','home','sports')),
    brand integer NOT NULL CHECK (brand >= 0),
    title text NOT NULL,
    price integer NOT NULL CHECK (price >= 0),
    stock integer NOT NULL CHECK (stock >= 0),
    attrs jsonb NOT NULL CHECK ((attrs @@ 'strict $.reviews.type() == "number" &&
    $.reviews >= 0 &&
    $.reviews <= 2147483647 &&
    $.reviews.floor() == $.reviews &&
    $.description.type() == "string" &&
    $.warranty.months.type() == "number" &&
    $.warranty.months >= 0 &&
    $.warranty.months <= 2147483647 &&
    $.warranty.months.floor() == $.warranty.months') IS TRUE),
    CHECK (jsonb_typeof(attrs->'note') IN ('null','string'))
);

INSERT INTO hybrid.products SELECT id, doc->>'category', (doc->>'brand')::integer, doc->>'title',
    (doc->>'price')::integer, (doc->>'stock')::integer, doc->'attrs' FROM public.source WHERE id <= 1000000 ORDER BY id;

CREATE VIEW hybrid.canonical AS SELECT id, jsonb_build_object(
    'category', category, 'brand', brand, 'title', title, 'price', price, 'stock', stock,
    'attrs', attrs) AS doc FROM hybrid.products;

CREATE INDEX brand_idx ON hybrid.products (brand);

CREATE INDEX price_idx ON hybrid.products (price);

CREATE INDEX category_idx ON hybrid.products (category);

CREATE INDEX warranty_idx ON hybrid.products (category, ((attrs#>>'{warranty,months}')::integer));

VACUUM (ANALYZE) hybrid.products;

CREATE SCHEMA flat;

CREATE TABLE flat.products (
    id bigint PRIMARY KEY CHECK (id > 0),
    category text NOT NULL CHECK (category IN ('apparel','electronics','home','sports')),
    brand integer NOT NULL CHECK (brand >= 0),
    title text NOT NULL,
    price integer NOT NULL CHECK (price >= 0),
    stock integer NOT NULL CHECK (stock >= 0),
    months integer NOT NULL CHECK (months >= 0),
    reviews integer NOT NULL CHECK (reviews >= 0),
    note text, note_present boolean NOT NULL CHECK (note_present OR note IS NULL),
    description text NOT NULL,
    size text CHECK ((category = 'apparel') = (size IS NOT NULL)),
    fabric text CHECK ((category = 'apparel') = (fabric IS NOT NULL)),
    watts integer CHECK ((category = 'electronics') = (watts IS NOT NULL)),
    connector text CHECK ((category = 'electronics') = (connector IS NOT NULL)),
    width_mm integer CHECK ((category = 'home') = (width_mm IS NOT NULL)),
    finish text CHECK ((category = 'home') = (finish IS NOT NULL)),
    weight_g integer CHECK ((category = 'sports') = (weight_g IS NOT NULL)),
    activity text CHECK ((category = 'sports') = (activity IS NOT NULL))
);

INSERT INTO flat.products SELECT id, doc->>'category', (doc->>'brand')::integer, doc->>'title',
    (doc->>'price')::integer, (doc->>'stock')::integer,
    (doc#>>'{attrs,warranty,months}')::integer, (doc#>>'{attrs,reviews}')::integer,
    doc#>>'{attrs,note}', jsonb_exists(doc->'attrs','note'), doc#>>'{attrs,description}',
    (doc#>>'{attrs,size}')::text, (doc#>>'{attrs,fabric}')::text,
    (doc#>>'{attrs,watts}')::integer, (doc#>>'{attrs,connector}')::text,
    (doc#>>'{attrs,width_mm}')::integer, (doc#>>'{attrs,finish}')::text,
    (doc#>>'{attrs,weight_g}')::integer, (doc#>>'{attrs,activity}')::text FROM public.source WHERE id <= 1000000 ORDER BY id;

CREATE VIEW flat.canonical AS SELECT id, jsonb_build_object(
    'category', category, 'brand', brand, 'title', title, 'price', price, 'stock', stock,
    'attrs', jsonb_build_object('warranty',jsonb_build_object('months',months),
             'reviews',reviews,'description',description)
    || CASE WHEN note_present THEN jsonb_build_object('note',note) ELSE '{}'::jsonb END
    || CASE category
        WHEN 'apparel' THEN jsonb_build_object('size', products.size, 'fabric', products.fabric)
        WHEN 'electronics' THEN jsonb_build_object('watts', products.watts, 'connector', products.connector)
        WHEN 'home' THEN jsonb_build_object('width_mm', products.width_mm, 'finish', products.finish)
        WHEN 'sports' THEN jsonb_build_object('weight_g', products.weight_g, 'activity', products.activity)
       END) AS doc FROM flat.products;

CREATE INDEX brand_idx ON flat.products (brand);

CREATE INDEX price_idx ON flat.products (price);

CREATE INDEX category_idx ON flat.products (category);

CREATE INDEX warranty_idx ON flat.products (category, months);

VACUUM (ANALYZE) flat.products;

CREATE SCHEMA generated;

CREATE TABLE generated.products (
    id bigint PRIMARY KEY CHECK (id > 0),
    doc jsonb NOT NULL CHECK ((doc @@ 'strict $.category.type() == "string" &&
    $.brand.type() == "number" &&
    $.brand >= 0 &&
    $.brand <= 2147483647 &&
    $.brand.floor() == $.brand &&
    $.title.type() == "string" &&
    $.price.type() == "number" &&
    $.price >= 0 &&
    $.price <= 2147483647 &&
    $.price.floor() == $.price &&
    $.stock.type() == "number" &&
    $.stock >= 0 &&
    $.stock <= 2147483647 &&
    $.stock.floor() == $.stock &&
    $.attrs.reviews.type() == "number" &&
    $.attrs.reviews >= 0 &&
    $.attrs.reviews <= 2147483647 &&
    $.attrs.reviews.floor() == $.attrs.reviews &&
    $.attrs.description.type() == "string" &&
    $.attrs.warranty.months.type() == "number" &&
    $.attrs.warranty.months >= 0 &&
    $.attrs.warranty.months <= 2147483647 &&
    $.attrs.warranty.months.floor() == $.attrs.warranty.months') IS TRUE),
    CHECK (doc->>'category' IN ('apparel','electronics','home','sports')),
    CHECK (jsonb_typeof(doc#>'{attrs,note}') IN ('null','string')),
    brand integer GENERATED ALWAYS AS ((doc->>'brand')::integer) STORED
);

INSERT INTO generated.products (id, doc) SELECT id, doc FROM public.source WHERE id <= 1000000 ORDER BY id;

CREATE VIEW generated.canonical AS SELECT id, doc FROM generated.products;

CREATE INDEX brand_idx ON generated.products (brand);

CREATE INDEX price_idx ON generated.products (((doc->>'price')::integer));

CREATE INDEX category_idx ON generated.products ((doc->>'category'));

CREATE INDEX warranty_idx ON generated.products ((doc->>'category'), ((doc#>>'{attrs,warranty,months}')::integer));

VACUUM (ANALYZE) generated.products;

CREATE SCHEMA hot;

CREATE TABLE hot.products (
    id bigint PRIMARY KEY CHECK (id > 0),
    category text NOT NULL CHECK (category IN ('apparel','electronics','home','sports')),
    brand integer NOT NULL CHECK (brand >= 0),
    title text NOT NULL,
    price integer NOT NULL CHECK (price >= 0),
    stock integer NOT NULL CHECK (stock >= 0),
    attrs jsonb NOT NULL CHECK ((attrs @@ 'strict $.description.type() == "string" &&
    $.warranty.months.type() == "number" &&
    $.warranty.months >= 0 &&
    $.warranty.months <= 2147483647 &&
    $.warranty.months.floor() == $.warranty.months') IS TRUE),
    CHECK (jsonb_typeof(attrs->'note') IN ('null','string')),
    reviews integer NOT NULL CHECK (reviews >= 0),
    CHECK (NOT jsonb_exists(attrs, 'reviews'))
);

INSERT INTO hot.products SELECT id, doc->>'category', (doc->>'brand')::integer, doc->>'title',
    (doc->>'price')::integer, (doc->>'stock')::integer, (doc->'attrs')-'reviews', (doc#>>'{attrs,reviews}')::integer FROM public.source WHERE id <= 1000000 ORDER BY id;

CREATE VIEW hot.canonical AS SELECT id, jsonb_build_object(
    'category', category, 'brand', brand, 'title', title, 'price', price, 'stock', stock,
    'attrs', attrs || jsonb_build_object('reviews',reviews)) AS doc FROM hot.products;

CREATE INDEX brand_idx ON hot.products (brand);

CREATE INDEX price_idx ON hot.products (price);

CREATE INDEX category_idx ON hot.products (category);

CREATE INDEX warranty_idx ON hot.products (category, ((attrs#>>'{warranty,months}')::integer));

VACUUM (ANALYZE) hot.products;
