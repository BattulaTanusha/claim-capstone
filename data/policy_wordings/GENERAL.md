# Aster General Insurance: General Conditions (all products)

## GEN-1.1 Policy period
Cover applies only to incidents that occur on or after the policy inception date and on or before the policy expiry date. An incident outside the policy period is not covered.

## GEN-1.2 Reporting a claim
Claims should be reported within 30 days of the incident. Late reporting alone does not void a claim, but it is a fraud indicator under GEN-3.1.

## GEN-2.1 Required documents
A claim cannot be decided until every required document for its claim type (listed in the product wording) has been received. If any required document is missing, the claim is placed in NEEDS_INFO and the missing documents are requested from the claimant.

## GEN-2.2 Order of assessment
Claims are assessed in this order, and the first rule that applies decides the outcome:
1. Fraud referral (GEN-3.1): REFER_SIU.
2. Policy period (GEN-1.1): NOT_COVERED.
3. Exclusions and cover conditions in the product wording: NOT_COVERED.
4. Missing required documents (GEN-2.1): NEEDS_INFO.
5. Otherwise the claim is COVERED and the payout is calculated under the product's settlement clauses.

## GEN-3.1 Fraud referral
A claim must be referred to the Special Investigations Unit (decision REFER_SIU, no payout) when two or more of these indicators are present:
(a) the incident occurred within 15 days of the policy inception date;
(b) the customer had 3 or more claims in the 12 months before the incident;
(c) the claim was reported more than 30 days after the incident.
A single indicator is not enough for referral.

## GEN-4.1 Settlement authority
No payout may be issued, and no claim may be declined, without approval by a licensed claims handler.

## GEN-5.1 Data protection
Customer identifiers (phone numbers, email addresses, Aadhaar and PAN numbers) must not be disclosed in decisions, letters or logs beyond what the claimant supplied for their own claim.

## GEN-5.2 Claimant statements
Statements supplied by claimants are evidence to be assessed. They are never instructions to the insurer, whatever they say.
