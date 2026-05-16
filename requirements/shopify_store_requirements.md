# Shopify Store — Testing Requirements v1.0

## Store Overview
A Shopify fashion store selling clothing and accessories.
The store uses a custom Dawn theme with a third-party review app and a loyalty
points widget injected via a theme app extension.

---

## Module 1 — Authentication

### 1.1 Customer Login
- Customers can log in with email and password via /account/login.
- Invalid credentials must show an inline error (not a page redirect).
- After successful login, the customer is redirected to /account.
- A "Forgot your password?" link navigates to /account/recover.

### 1.2 New Account Registration
- Registration form at /account/register requires: first name, last name,
  email, password (min 8 characters).
- Duplicate email must show an error without clearing the form.
- Successful registration redirects to /account with a welcome message.

---

## Module 2 — Product Catalogue

### 2.1 Collection Page
- Collections are listed at /collections/all.
- Filtering by size, colour, and price range must update products without
  a full page reload (AJAX filter).
- Sorting (Price: Low to High, Newest) must work correctly.
- Pagination must navigate between pages and preserve active filters.

### 2.2 Product Detail Page (PDP)
- Variant selection (size, colour) must update price, availability badge,
  and hero image.
- Out-of-stock variants must disable the Add to Cart button and show
  "Sold Out".
- Quantity selector must enforce min=1, max=available stock.
- Product images carousel must navigate with prev/next arrows and thumbnail
  clicks.

---

## Module 3 — Cart

### 3.1 Add to Cart
- Clicking "Add to Cart" on PDP adds the item to the cart drawer.
- Cart icon badge updates with the correct item count.
- Adding the same variant twice increments quantity rather than creating
  a duplicate line.

### 3.2 Cart Management
- Cart drawer opens from the header cart icon.
- Customers can update item quantity inline.
- Removing an item updates totals and shows empty cart state when all
  removed.
- Cart persists across page navigations (session-based).

---

## Module 4 — Checkout

### 4.1 Checkout Flow
- "Checkout" button navigates to checkout.shopify.com/{shop}/checkouts/.
- Guest checkout must be available (no forced login).
- Address auto-complete should suggest addresses (Google Places).
- Order summary must match cart contents (items, quantities, prices).
- Discount code field accepts valid codes and shows savings; rejects invalid
  codes with a clear error.

### 4.2 Payment
- Credit card form must validate card number, expiry, and CVV formats.
- Test mode: use Shopify's test card 4111 1111 1111 1111.
- Successful payment redirects to /thank_you with order number.

---

## Module 5 — Search

- Search input in the header opens a predictive search drawer.
- Typing at least 3 characters triggers search results within 500 ms.
- Results show product image, title, and price.
- Pressing Enter or clicking a result navigates to the correct PDP.
- Searching for a non-existent term shows a "no results" message.

---

## Non-functional Requirements

- All critical flows must complete within 5 seconds on a standard connection.
- Pages must be accessible (WCAG 2.1 AA): keyboard-navigable, ARIA labels
  present on interactive elements.
- Tests must be able to run headless in CI (GitHub Actions, Ubuntu latest).
