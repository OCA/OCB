# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import datetime, timedelta
from freezegun import freeze_time
from lxml import html
from odoo import Command, fields
from odoo.tests import tagged, HttpCase
from odoo.tools import SQL

from odoo.addons.product.tests.test_product_attribute_value_config import (
    TestProductAttributeValueCommon,
)
from odoo.addons.website_sale.tests.common import MockRequest, WebsiteSaleCommon


@tagged('post_install', '-at_install')
class TestWebsiteSaleProductFilters(WebsiteSaleCommon, TestProductAttributeValueCommon, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.WebsiteSnippetFilter = cls.env['website.snippet.filter'].with_context({
            'limit': 16,
            'search_domain': [],
            'allowed_company_ids': cls.env.company.ids,
        })

        # Computer accessories
        cls.color_attribute = cls.env['product.attribute'].create({
            'name': "Color",
            'value_ids': [
                Command.create({'name': name})
                for name in ("Black", "Grey", "White", "Beige", "Red", "Pink")
            ],
        })
        cls.env['product.template.attribute.line'].create({
            'product_tmpl_id': cls.computer_case.id,
            'attribute_id': cls.color_attribute.id,
            'value_ids': [Command.set(cls.color_attribute.value_ids.ids)],
        })
        cls.computer_case.website_published = True
        cls.black_case_M = cls.computer_case.product_variant_ids.filtered_domain([
            ('product_template_attribute_value_ids.name', 'in', "Black"),
            ('product_template_attribute_value_ids.name', 'in', "M"),
        ])
        cls.pink_case_M = cls.computer_case.product_variant_ids.filtered_domain([
            ('product_template_attribute_value_ids.name', 'in', "Pink"),
            ('product_template_attribute_value_ids.name', 'in', "M"),
        ])
        cls.pink_case_L = cls.computer_case.product_variant_ids.filtered_domain([
            ('product_template_attribute_value_ids.name', 'in', "Pink"),
            ('product_template_attribute_value_ids.name', 'in', "L"),
        ])
        cls.monitor = cls.env['product.template'].create({
            'name': "Super Computer Monitor",
            'list_price': 200,
            'website_published': True,
        })
        cls.accessories = cls.computer_case.product_variant_ids + cls.monitor.product_variant_id
        cls.computer.write({
            'company_id': False,
            'website_published': True,
            'accessory_product_ids': cls.accessories.ids,
        })

        # Computer alternatives
        cls.windows_pc = cls._create_product(
            name='Windows PC',
            lst_price=1000.0,
            standard_price=800.0,
            alternative_product_ids=[Command.set(cls.computer.ids)],
        ).product_tmpl_id
        cls.mac = cls._create_product(
            name='Mac',
            uom_id=cls.uom_dozen.id,
            lst_price=200.0,
            standard_price=160.0,
            alternative_product_ids=[Command.link(cls.computer.id), Command.link(cls.windows_pc.id)]
        ).product_tmpl_id

        # More generic products to get the number of product templates to 17
        generics = cls.env['product.template'].create([{
            'name': f"Generic product {i}",
            'company_id': False,
            'website_published': True,
        } for i in range(1, 13)])

        cls.product_tmpls = (
            cls.computer_case + cls.monitor + cls.computer + cls.windows_pc + cls.mac + generics
        )

        # Archive all products not relevant to the test suite, bypassing ORM constraints
        cls.env.invalidate_all()
        cls.env.cr.execute(SQL('; ').join(
            SQL(
                'UPDATE %s SET active = false WHERE id NOT IN %s',
                SQL.identifier(recs._table), recs._ids,
            ) for recs in (cls.product_tmpls.product_variant_ids, cls.product_tmpls)
        ))

    def assert_snippet_filters_route_public_access(self, filter, products, **kwargs):
        """Assert the access as a public user to the data returned by the route /website/snippet/filters"""

        result = self.url_open("/website/snippet/filters", json={"params": {
            "filter_id": filter.id,
            "template_key": "website_sale.dynamic_filter_template_product_product_products_item",
            "limit": 16,
            "search_domain": [],
            **kwargs,
        }}).json()["result"]
        self.assertEqual(len(result), len(products))
        for product, html_description in zip(products, result):
            tree = html.fromstring(html_description)
            self.assertEqual(tree.xpath('//h6')[0].text_content().strip(), product.display_name)
            self.assertEqual(
                tree.xpath('//*[@name="product_price"]/span')[0].text,
                self.env['ir.qweb.field.float'].value_to_html(product.lst_price, {'precision': 2})
            )

        # A visitor / public user must not be able to guess the cost price of sold products through the search domain
        with self.assertLogs("odoo.http", "WARNING") as logs:
            result = self.url_open("/website/snippet/filters", json={"params": {
                "filter_id": filter.id,
                "template_key": "website_sale.dynamic_filter_template_product_product_products_item",
                "limit": 16,
                "search_domain": [("standard_price", "=", 42)],
                **kwargs,
            }}).json()
            self.assertIn('You do not have enough rights to access the field "standard_price"', logs.output[0])
            self.assertTrue(result.get('error'))

    def test_latest_sold_filter(self):
        """Check the latest sold filter after selling 1 computer and 3 different cases.

        When showing variants, the computer should be the most sold product.
        When hiding variants, the case should be the most sold product.
        """
        computer = self.computer.product_variant_id
        self.empty_cart.write({
            'website_id': self.website.id,
            'order_line': [
                Command.create({'product_id': product_id})
                for product_id in (computer + self.pink_case_M + self.pink_case_L).ids
            ],
        })
        self.empty_cart.action_confirm()

        self.cart.order_line.unlink()
        self.cart.write({
            'website_id': self.website.id,
            'order_line': [
                Command.create({'product_id': product_id})
                for product_id in (computer + self.black_case_M).ids
            ],
        })
        self.cart.action_confirm()

        dyn_filter = self.env.ref('website_sale.dynamic_filter_latest_sold_products')
        with MockRequest(self.env, website=self.website):
            with_variants = self.WebsiteSnippetFilter.with_context(
                dynamic_filter=dyn_filter,
                hide_variants=False,
                website_id=self.website.id,
            )._get_products('latest_sold')
            self.assertSetEqual(
                {p['product_id'] for p in with_variants},
                {computer.id, *(self.pink_case_L + self.pink_case_M + self.black_case_M).ids},
                '"Latest sold" filter should return 4 products without hiding variants',
            )
            self.assertEqual(
                with_variants[0]['product_id'],
                computer.id,
                "When showing variants, `computer` should be the most sold product",
            )

            no_variants = self.WebsiteSnippetFilter.with_context(
                dynamic_filter=dyn_filter,
                hide_variants=True,
                website_id=self.website.id,
            )._get_products('latest_sold')
            self.assertSetEqual(
                {p['product_id'] for p in no_variants},
                {computer.id, self.computer_case.product_variant_id.id},
                '"Latest sold" filter should return 2 products when hiding variants',
            )
            self.assertEqual(
                no_variants[0]['product_id'],
                self.computer_case.product_variant_id.id,
                "When hiding variants, `computer_case` should be the most sold product",
            )

        self.assert_snippet_filters_route_public_access(
            dyn_filter,
            computer + self.black_case_M + self.pink_case_M + self.pink_case_L
        )

    def test_latest_viewed_filter(self):
        """Check the latest viewed filter after viewing 2 different cases and 1 computer.

        When showing variants, the filter should return 3 items.
        When hiding variants, the filter should return 2 items.
        """
        viewed_products = self.black_case_M + self.pink_case_L + self.computer.product_variant_id
        dyn_filter = self.env.ref('website_sale.dynamic_filter_latest_viewed_products')
        with MockRequest(self.env, website=self.website):
            visitor = self.env['website.visitor']._upsert_visitor(self.env.user.partner_id.id)
            self.env['website.track'].create([{
                'visitor_id': visitor[0],
                'product_id': product_id,
            } for product_id in viewed_products.ids])
            with_variants = self.WebsiteSnippetFilter.with_context(
                dynamic_filter=dyn_filter,
                hide_variants=False,
            )._get_products('latest_viewed')
            self.assertSetEqual(
                {p['product_id'] for p in with_variants},
                set(viewed_products.ids),
                'When showing variants, "Latest viewed" filter should return viewed variants',
            )

            no_variants = self.WebsiteSnippetFilter.with_context(
                dynamic_filter=dyn_filter,
                hide_variants=True,
            )._get_products('latest_viewed')
            self.assertSetEqual(
                {p['product_id'] for p in no_variants},
                {self.computer_case.product_variant_id.id, self.computer.product_variant_id.id},
                'When hiding variants, "Latest viewed" filter should return 1 variant per template',
            )

        now = datetime.now()
        for i, product in enumerate(viewed_products):
            with freeze_time(now - timedelta(seconds=i)):
                self.url_open("/shop/products/recently_viewed_update", json={"params": {"product_id": product.id}})

        self.assert_snippet_filters_route_public_access(dyn_filter, viewed_products)

    def test_recently_sold_with_filter(self):
        """Check the recently-sold-with filter after selling 1 computer, 1 monitor & 1 case.

        When showing variants, the filter should return the sold variants.
        When hiding variants, the filter should return the default variants.
        """
        computer = self.computer.product_variant_id
        monitor = self.monitor.product_variant_id
        self.empty_cart.write({
            'website_id': self.website.id,
            'order_line': [
                Command.create({'product_id': product_id})
                for product_id in (computer + monitor + self.pink_case_L).ids
            ],
        })
        self.empty_cart.action_confirm()

        dyn_filter = self.env.ref('website_sale.dynamic_filter_cross_selling_recently_sold_with')
        with MockRequest(self.env, website=self.website):
            with_variants = self.WebsiteSnippetFilter.with_context(
                dynamic_filter=dyn_filter,
                hide_variants=False,
                website_id=self.website.id,
            )._get_products('recently_sold_with', product_template_id=str(self.computer.id))
            self.assertSetEqual(
                {p['product_id'] for p in with_variants},
                {self.monitor.product_variant_id.id, self.pink_case_L.id},
                '"Recently sold with" filter should return sold variants when showing variants',
            )

            no_variants = self.WebsiteSnippetFilter.with_context(
                dynamic_filter=dyn_filter,
                hide_variants=True,
                website_id=self.website.id,
            )._get_products('recently_sold_with', product_template_id=str(self.computer.id))
            self.assertSetEqual(
                {p['product_id'] for p in no_variants},
                {self.monitor.product_variant_id.id, self.computer_case.product_variant_id.id},
                '"Recently sold with" filter should return generic variants when hiding variants',
            )

        self.assert_snippet_filters_route_public_access(
            dyn_filter,
            self.pink_case_L + monitor,
            productTemplateId=str(self.computer.id)
        )

    def test_accessories_filter(self):
        """Check the accessories filter on the computer product.

        When showing variants, the filter should return 16 (limit) accessory products.
        When hiding variants, the filter should return 2 products: monitor & case.
        """
        dyn_filter = self.env.ref('website_sale.dynamic_filter_cross_selling_accessories')
        with MockRequest(self.env, website=self.website):
            with_variants = self.WebsiteSnippetFilter.with_context(
                dynamic_filter=dyn_filter,
                hide_variants=False,
            )._get_products('accessories', product_template_id=str(self.computer.id))
            self.assertListEqual(
                [p['product_id'] for p in with_variants],
                self.computer_case.product_variant_ids.ids[:16],
                "Accessories filter should return 16 results when showing variants",
            )

            no_variants = self.WebsiteSnippetFilter.with_context(
                dynamic_filter=dyn_filter,
                hide_variants=True,
            )._get_products('accessories', product_template_id=str(self.computer.id))
            self.assertListEqual(
                [p['product_id'] for p in no_variants],
                self.accessories.product_variant_id.ids,
                "Accessories filter should return 2 results when hiding variants",
            )

        self.assert_snippet_filters_route_public_access(
            dyn_filter,
            self.computer_case.product_variant_ids[:16],
            productTemplateId=str(self.computer.id)
        )

    def test_alternative_products_filter(self):
        """Check the alternative products filter on the Mac product.

        When showing variants, the filter should return 16 (limit) alternative products.
        When hiding variants, the filter should return 2 products: computer & Windows PC.
        """
        dyn_filter = self.env.ref('website_sale.dynamic_filter_cross_selling_alternative_products')
        with MockRequest(self.env, website=self.website):
            with_variants = self.WebsiteSnippetFilter.with_context(
                dynamic_filter=dyn_filter,
                hide_variants=False,
            )._get_products('alternative_products', product_template_id=str(self.mac.id))
            self.assertListEqual(
                [p['product_id'] for p in with_variants],
                self.mac.alternative_product_ids.product_variant_ids.ids[:16],
                "Alternative products filter should return 16 results when showing variants",
            )

            no_variants = self.WebsiteSnippetFilter.with_context(
                dynamic_filter=dyn_filter,
                hide_variants=True,
            )._get_products('alternative_products', product_template_id=str(self.mac.id))
            self.assertListEqual(
                [p['product_id'] for p in no_variants],
                [self.computer.product_variant_id.id, self.windows_pc.product_variant_id.id],
                "Alternative products filter should return 2 results when hiding variants",
            )

        self.assert_snippet_filters_route_public_access(
            dyn_filter,
            self.mac.alternative_product_ids.product_variant_ids[:16],
            productTemplateId=str(self.mac.id)
        )

    def test_newest_products_filter(self):
        """Check the newest products filter.

        When showing variants, the filter should return 16 variants with repeating templates.
        When hiding variants, the filter should return 16 templates, all unique.

        This filter is unique in that it's defined in `data/data.xml`, and hence can't be called
        via the `_get_products` method.
        """
        # Ensure we're working with a known set of products
        self.env['product.template'].search([('id', 'not in', self.product_tmpls.ids)]).write({
            'sale_ok': False,
        })

        dyn_filter = self.env.ref('website_sale.dynamic_filter_newest_products')
        with MockRequest(self.env, website=self.website):
            with_variants = dyn_filter._prepare_values(search_domain=[])
            self.assertEqual(
                len(with_variants),
                16,
                "When displaying newest variants, 16 records should be shown",
            )
            self.assertLess(
                len({p['product_template_id'] for p in with_variants}),
                16,
                "When displaying newest variants, some product templates should be repeating",
            )

            no_variants = dyn_filter._prepare_values(search_domain=['hide_variants'])
            self.assertEqual(len(no_variants), 16)
            self.assertEqual(
                len({p['product_template_id'] for p in no_variants}),
                16,
                "When displaying newest product templates, 16 unique templates should be shown",
            )

        products = self.computer_case.product_variant_ids[:16]
        now = datetime.now()
        for i, product in enumerate(products):
            self.env.cr.execute(
                "UPDATE product_product SET create_date = %s WHERE id = %s",
                (fields.Datetime.to_string(now + timedelta(seconds=i)), product.id)
            )
        self.assert_snippet_filters_route_public_access(dyn_filter, products.sorted(reverse=True))

    def _get_accessory_without_variants(self, accessories):
        """Return the values of the only card of an accessories snippet hiding variants."""
        self.computer.accessory_product_ids = accessories
        dyn_filter = self.env.ref('website_sale.dynamic_filter_cross_selling_accessories')
        with MockRequest(self.env, website=self.website, website_sale_current_pl=self.pricelist.id):
            [values] = self.WebsiteSnippetFilter.with_context(
                dynamic_filter=dyn_filter,
                hide_variants=True,
            )._get_products('accessories', product_template_id=str(self.computer.id))
        return values

    def test_hidden_variants_price_extra(self):
        """When hiding variants, show the price of the variant the product page opens on, and the
        name of the template.
        """
        self.computer_case.taxes_id = False
        self.computer_case._get_first_possible_combination()[0].price_extra = 7.0

        values = self._get_accessory_without_variants(self.computer_case.product_variant_ids)
        self.assertEqual(values['price'], self.computer_case.list_price + 7.0)
        self.assertEqual(values['display_name'], self.computer_case.name)

    def test_hidden_variants_price_with_variant_pricelist_rule(self):
        """When hiding variants, apply the pricelist rule of the variant the product page opens on."""
        self._enable_pricelists()
        self.computer_case.taxes_id = False
        variants = self.computer_case.product_variant_ids
        default_variant = self.computer_case._get_variant_for_combination(
            self.computer_case._get_first_possible_combination(),
        )
        # Sort another variant first, as `product_variant_id` may not be the default variant
        (variants - default_variant)[0].default_code = 'A'
        self.computer_case.invalidate_recordset()
        self.assertNotEqual(self.computer_case.product_variant_id, default_variant)
        self.pricelist.item_ids = [
            Command.create({
                'applied_on': '0_product_variant',
                'product_id': variant.id,
                'compute_price': 'fixed',
                'fixed_price': 80.0 if variant == default_variant else 90.0,
            })
            for variant in variants
        ]

        values = self._get_accessory_without_variants(variants)
        self.assertEqual(values['price'], 80.0)

    def test_hidden_variants_price_missing_default_variant(self):
        """When the variant the product page opens on is not created yet, show the template price
        with the extra price of its attribute values, and don't create the variant.
        """
        attribute = self.env['product.attribute'].create({
            'name': "Dynamic",
            'create_variant': 'dynamic',
            'value_ids': [Command.create({'name': f"Value {i}"}) for i in range(3)],
        })
        template = self.env['product.template'].create({
            'name': "Dynamic Product",
            'list_price': 100.0,
            'taxes_id': False,
            'website_published': True,
            'attribute_line_ids': [Command.create({
                'attribute_id': attribute.id,
                'value_ids': [Command.set(attribute.value_ids.ids)],
            })],
        })
        default, *others = template.attribute_line_ids.product_template_value_ids
        variants = self.env['product.product'].concat(*(
            template._create_product_variant(value) for value in others
        ))
        default.price_extra = 7.0

        values = self._get_accessory_without_variants(variants)
        self.assertEqual(values['price'], 107.0)
        self.assertEqual(template.product_variant_ids, variants)

    def test_shop_attribute_filters_remain_when_changing_page(self):
        self.env['product.attribute'].search([]).write({'visibility': 'hidden'})
        self.color_attribute.visibility = 'visible'
        self.size_attribute.visibility = 'visible'
        self.env['website'].get_current_website().shop_ppg = 1
        computer_case_copy = self.computer_case.copy()
        computer_case_copy.website_published = True
        self.start_tour('/shop', 'shop_attribute_filters_remain_when_changing_page')

    def test_product_public_category_model_access(self):
        """Ensure that access to models not linked to a dynamic snippet filter is denied."""

        product_public_category_filter = self.env.ref('website_sale.dynamic_filter_category_list')
        result = self.url_open("/website/snippet/filters", json={"params": {
            "template_key": "website_sale.dynamic_filter_template_product_public_category_default",
            "filter_id": product_public_category_filter.id,
            "res_model": "product.template",
            "search_domain": [],
            "res_id": self.computer.id,
            "limit": 1,
        }}).json().get('result', [])
        self.assertEqual(len(result), 0)

    def test_newest_products_filter_unpublished_access(self):
        """Ensure unpublished products cannot be fetched using a mono-record snippet configuration"""

        product_filter = self.env.ref('website_sale.dynamic_filter_newest_products')
        # Unpublish products. The product dynamic snippet should be empty.
        products = self.env['product.product'].search([])
        products.write({'website_published': False})
        result = self.url_open("/website/snippet/filters", json={"params": {
            "template_key": "website_sale.dynamic_filter_template_product_product_products_item",
            "filter_id": product_filter.id,
            "res_model": "product.product",
            "search_domain": [],
            "res_id": self.computer.product_variant_id.id,
            "limit": 1,
        }}).json().get('result', [])
        self.assertEqual(len(result), 0)
