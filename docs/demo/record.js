#!/usr/bin/env node
/*
 * Records the raw scenes of docs/demo.gif as timed screenshot frames.
 * See README.md next to this file for the full regeneration steps.
 *
 *   BEFORE_URL=http://127.0.0.1:8081 AFTER_URL=http://127.0.0.1:8082 \
 *       node record.js <out_dir>
 *
 * BEFORE_URL serves a stock demo database (point_of_sale, pos_restaurant),
 * AFTER_URL the same plus this repository's addons. Both use admin/admin.
 * Each scene lands in <out_dir>/<scene>/ with a frames.txt concat list that
 * keeps the real timing; the mascot PNGs land in <out_dir>/mascot/.
 */
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');

const OUT = path.resolve(process.argv[2] || 'demo-build');
const BEFORE_URL = process.env.BEFORE_URL || 'http://127.0.0.1:8081';
const AFTER_URL = process.env.AFTER_URL || 'http://127.0.0.1:8082';
const VIEWPORT = { width: 1280, height: 720 };
const HERE = __dirname;

// Mood and line of the mascot for each scene (rendered by mascot.html).
const MASCOT = {
    before: ['grumpy', 'Stock demo DB: set up printers and payments by hand?'],
    install: ['thinking', 'Add the addons and install once…'],
    after: ['happy', 'Multi-currency cash, online pay, cash drawer!'],
    restaurant: ['excited', 'Self-order and kitchen printers too. Ready to test!'],
};

async function recordScene(page, name, run) {
    const dir = path.join(OUT, name);
    fs.rmSync(dir, { recursive: true, force: true });
    fs.mkdirSync(dir, { recursive: true });
    const stamps = [];
    let recording = true;
    const loop = (async () => {
        while (recording) {
            const file = path.join(dir, `${String(stamps.length).padStart(4, '0')}.png`);
            try {
                await page.screenshot({ path: file });
                stamps.push([file, Date.now()]);
            } catch {
                await page.waitForTimeout(50);  // page is navigating
            }
        }
    })();
    await run();
    recording = false;
    await loop;
    let list = '';
    stamps.forEach(([file, t], i) => {
        const next = stamps[i + 1];
        list += `file '${file}'\nduration ${next ? (next[1] - t) / 1000 : 0.1}\n`;
    });
    list += `file '${stamps[stamps.length - 1][0]}'\n`;
    fs.writeFileSync(path.join(dir, 'frames.txt'), list);
    const seconds = (stamps[stamps.length - 1][1] - stamps[0][1]) / 1000;
    console.log(`${name}: ${stamps.length} frames, ${seconds.toFixed(1)}s`);
}

async function login(browser, url) {
    const context = await browser.newContext({ viewport: VIEWPORT });
    const page = await context.newPage();
    await page.goto(`${url}/web/login`);
    await page.fill('input[name=login]', 'admin');
    await page.fill('input[name=password]', 'admin');
    await page.click('button[type=submit]');
    await page.waitForURL(/\/odoo/);
    return page;
}

// Opens a shop's register from the POS dashboard, whatever its session state,
// and starts from an empty order.
async function openShop(page, url, shop) {
    await page.goto(`${url}/odoo/action-point_of_sale.action_client_pos_menu`);
    const card = page.locator('.o_kanban_record', { hasText: shop });
    await card.locator('button').first().click();
    await page.waitForURL(/\/pos\/ui/, { timeout: 60000, waitUntil: 'commit' });
    // Shops land on the product grid, restaurants on the floor plan.
    const ready = page.locator('article.product').or(page.getByRole('button', { name: 'New Order' }));
    const openRegister = page.getByText('Open Register');
    await ready.or(openRegister).first().waitFor({ timeout: 60000 });
    if (await openRegister.count()) {
        await openRegister.last().click();
        await ready.first().waitFor();
    }
    if (await page.locator('.order-container .orderline, .order-container li').count()) {
        await page.locator('.pos-topheader button:has(.fa-plus-circle), .list-plus-btn').first().click();
    }
    await page.waitForTimeout(500);
}

async function addProducts(page, names) {
    for (const name of names) {
        await page.locator('article.product', { hasText: name }).first().click({ timeout: 5000 });
        await page.waitForTimeout(550);
    }
}

async function renderMascots(browser) {
    const dir = path.join(OUT, 'mascot');
    fs.mkdirSync(dir, { recursive: true });
    const page = await browser.newPage({ viewport: { width: 420, height: 300 } });
    for (const [scene, [mood, say]] of Object.entries(MASCOT)) {
        for (const blink of [0, 1]) {
            const query = `mood=${mood}&blink=${blink}&say=${encodeURIComponent(say)}`;
            await page.goto(`file://${path.join(HERE, 'mascot.html')}?${query}`);
            await page.screenshot({ path: path.join(dir, `${scene}_${blink}.png`), omitBackground: true });
        }
    }
    await page.close();
}

(async () => {
    const browser = await chromium.launch({ channel: 'chrome' });
    await renderMascots(browser);
    const furniture = ['Cabinet with Doors', 'Desk Organizer', 'Desk Pad'];

    const before = await login(browser, BEFORE_URL);
    await openShop(before, BEFORE_URL, 'Furniture Shop');
    await recordScene(before, 'before', async () => {
        await addProducts(before, furniture);
        await before.getByRole('button', { name: 'Payment', exact: true }).first().click();
        await before.waitForTimeout(2500);
    });

    const term = await browser.newPage({ viewport: VIEWPORT });
    await term.goto(`file://${path.join(HERE, 'terminal.html')}`);
    await recordScene(term, 'install', async () => {
        await term.evaluate(() => window.play(22, 220));
        await term.waitForTimeout(900);
    });

    const after = await login(browser, AFTER_URL);
    await openShop(after, AFTER_URL, 'Furniture Shop');
    await recordScene(after, 'after', async () => {
        await addProducts(after, furniture);
        await after.getByRole('button', { name: 'Payment', exact: true }).first().click();
        await after.waitForTimeout(3000);
    });

    // The self-order menu only takes orders while the register is open.
    await openShop(after, AFTER_URL, 'Restaurant');
    const [{ access_token: token, id: configId }] = await after.evaluate(async () => {
        const response = await fetch('/web/dataset/call_kw', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ jsonrpc: '2.0', method: 'call', params: {
                model: 'pos.config', method: 'search_read', args: [[['name', '=', 'Restaurant']]],
                kwargs: { fields: ['access_token'], limit: 1 },
            } }),
        });
        return (await response.json()).result;
    });
    const selfUrl = `${AFTER_URL}/pos-self/${configId}?access_token=${token}`;
    const phone = await browser.newPage({ viewport: VIEWPORT });
    await phone.goto(`file://${path.join(HERE, 'phone.html')}?src=${encodeURIComponent(selfUrl)}`);
    const app = phone.frameLocator('#app');
    await app.getByText('Order Now').waitFor({ timeout: 60000 });
    await recordScene(phone, 'restaurant', async () => {
        await phone.waitForTimeout(900);
        const close = app.getByRole('button', { name: 'Close' });
        if (await close.count()) {
            await close.click();
        }
        await app.getByText('Order Now').click();
        const menu = app.getByText('Bacon Burger').first();
        const takeout = app.getByText('Takeout').first();
        await menu.or(takeout).first().waitFor();
        if (await takeout.isVisible()) {
            await phone.waitForTimeout(700);
            await takeout.click();
        }
        await menu.waitFor();
        await phone.waitForTimeout(900);
        const addToCart = app.getByRole('button', { name: 'Add to cart' });
        await app.getByText('Bacon Burger').first().click();
        await app.getByText('Belgian fresh homemade fries').click();
        await phone.waitForTimeout(700);
        await addToCart.click();
        await phone.waitForTimeout(900);
        await app.getByText('Coca-Cola').first().click();
        await phone.waitForTimeout(700);
        if (await addToCart.isVisible()) {
            await addToCart.click();
        }
        await phone.waitForTimeout(2200);
    });

    await browser.close();
})();
