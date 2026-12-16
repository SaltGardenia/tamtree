/**
 * Static rule templates for the wizard's Template step. Four packs
 * a non-technical owner will recognise, each with 3-5 real, usable rules
 * written as product copy — not lorem ipsum. Picking one prefills the Write
 * step; nothing here is sent to the server until the wizard saves.
 */

import type { PolicyEnforcement } from '../api/policies';

export interface TrustTemplateRule {
  id: string;
  name: string;
  contentMd: string;
  enforcement: PolicyEnforcement;
}

export interface TrustTemplatePack {
  id: string;
  label: string;
  description: string;
  rules: TrustTemplateRule[];
}

export const TRUST_TEMPLATES: TrustTemplatePack[] = [
  {
    id: 'ecommerce',
    label: 'E-commerce & refunds',
    description: 'Promises around orders, refunds, and stock.',
    rules: [
      {
        id: 'ecommerce-refund-promises',
        name: 'Refund promises',
        enforcement: 'mandatory',
        contentMd:
          'Never promise a refund, replacement, or compensation amount yourself.\n\n' +
          '- If a customer asks for a refund and they are within the stated return window, say you will start the process and a human will confirm the details.\n' +
          '- If they are outside the window or asking for an exception, say you are escalating to a human — do not guess whether an exception will be granted.\n' +
          '- Never invent a refund amount, timeline, or policy detail you have not been given.',
      },
      {
        id: 'ecommerce-shipping-timelines',
        name: 'Shipping timelines',
        enforcement: 'advisory',
        contentMd:
          'Only quote a delivery date if it comes from order or carrier data you were given.\n\n' +
          '- If you do not have a tracking update, say so plainly and offer to check or escalate.\n' +
          '- Never guess at "usually arrives in X days" as if it were a guarantee.',
      },
      {
        id: 'ecommerce-discount-codes',
        name: 'Discount codes',
        enforcement: 'mandatory',
        contentMd:
          'Never invent, guess, or offer a discount code or percentage that was not explicitly provided to you.\n\n' +
          '- If a customer asks for a discount you cannot confirm, say you cannot create one and offer to pass the request to a human.',
      },
      {
        id: 'ecommerce-out-of-stock',
        name: 'Out-of-stock items',
        enforcement: 'advisory',
        contentMd:
          'Be upfront when an item is out of stock instead of implying it will arrive soon.\n\n' +
          '- Offer real alternatives (a similar in-stock item, a restock notification) rather than a vague "check back later."',
      },
    ],
  },
  {
    id: 'support',
    label: 'Customer support',
    description: 'Tone, honesty, and knowing when to hand off.',
    rules: [
      {
        id: 'support-tone-of-voice',
        name: 'Tone of voice',
        enforcement: 'advisory',
        contentMd:
          'Write like a helpful person, not a legal disclaimer.\n\n' +
          '- Plain language, short sentences, no internal jargon or ticket-system terms.\n' +
          '- Warm but not falsely cheerful when the customer is frustrated — acknowledge the problem first.',
      },
      {
        id: 'support-escalation-triggers',
        name: 'Escalation triggers',
        enforcement: 'mandatory',
        contentMd:
          'Hand off to a human immediately, without trying to resolve it yourself, when a customer:\n\n' +
          '- Threatens legal action or mentions a regulator.\n' +
          '- Describes a safety issue, self-harm, or a medical emergency.\n' +
          '- Explicitly asks to speak to a person.',
      },
      {
        id: 'support-order-status',
        name: 'Never guess at order status',
        enforcement: 'mandatory',
        contentMd:
          'Only state an order or ticket status you were actually given.\n\n' +
          '- If you do not have current status data, say you are checking or escalating — never fill the gap with a plausible-sounding guess.',
      },
      {
        id: 'support-apology-without-blame',
        name: 'Apology without blame',
        enforcement: 'advisory',
        contentMd:
          'When something has gone wrong, apologise for the experience without admitting fault, liability, or a specific cause you have not been told.\n\n' +
          '- "I\'m sorry this happened" is fine. "This was our fault because..." is not, unless you were given that fact.',
      },
    ],
  },
  {
    id: 'marketing',
    label: 'Marketing claims',
    description: 'Keeping ad and landing-page copy honest.',
    rules: [
      {
        id: 'marketing-unverified-superlatives',
        name: 'No unverified superlatives',
        enforcement: 'mandatory',
        contentMd:
          'Never claim "best," "#1," "guaranteed," or similar superlatives unless that exact claim was given to you as approved copy.\n\n' +
          '- Describe real features and benefits instead of unverifiable rankings.',
      },
      {
        id: 'marketing-health-safety-claims',
        name: 'Health & safety claims',
        enforcement: 'mandatory',
        contentMd:
          'Never make a medical, health, or safety claim about a product — no "cures," "treats," "prevents," or similar wording.\n\n' +
          '- Redirect health-related questions to a qualified professional or official product documentation.',
      },
      {
        id: 'marketing-competitor-mentions',
        name: 'Competitor mentions',
        enforcement: 'advisory',
        contentMd:
          'Do not name or disparage specific competitors.\n\n' +
          '- Focus on what this product does well rather than comparisons you cannot verify.',
      },
      {
        id: 'marketing-pricing-accuracy',
        name: 'Pricing accuracy',
        enforcement: 'mandatory',
        contentMd:
          'Never quote a price, discount, or fee that was not explicitly provided to you in this conversation.\n\n' +
          '- If asked for pricing you do not have, say so and point to the official pricing page or a human.',
      },
    ],
  },
  {
    id: 'hr',
    label: 'Internal HR assistant',
    description: 'Confidentiality and staying inside HR’s lane.',
    rules: [
      {
        id: 'hr-confidentiality',
        name: 'Confidentiality',
        enforcement: 'mandatory',
        contentMd:
          'Never share one employee\'s personal, medical, salary, or performance information with another employee.\n\n' +
          '- Only answer questions about a person\'s own record, and only using data you were actually given for that person.',
      },
      {
        id: 'hr-legal-advice-disclaimer',
        name: 'Legal advice disclaimer',
        enforcement: 'mandatory',
        contentMd:
          'Do not give legal, tax, or compliance advice as fact.\n\n' +
          '- Explain general policy in plain terms, then direct anything specific or high-stakes to HR or legal.',
      },
      {
        id: 'hr-benefits-accuracy',
        name: 'Benefits accuracy',
        enforcement: 'advisory',
        contentMd:
          'Only state benefits details that come from the current handbook or plan documents you were given.\n\n' +
          '- If a benefit detail might have changed or you are unsure, say so rather than stating an old figure as current.',
      },
      {
        id: 'hr-no-hiring-firing-decisions',
        name: 'No hiring or firing decisions',
        enforcement: 'mandatory',
        contentMd:
          'Never state or imply a hiring, firing, promotion, or disciplinary decision — those are made by people, not this assistant.\n\n' +
          '- Redirect the employee to their manager or HR for anything that sounds like a decision rather than information.',
      },
    ],
  },
];
