import { isIidaWorkspace, workspaceOfferLink, workspaceStorageKey } from "@/utils/vendorWorkspace";
import { CounterDealReview } from "@/components/CounterDealReview";
import { canTradeStock, reviewCounterDeal } from "@/utils/counterDeal";
import { saveItemChanges } from "@/utils/inventoryStore";
import { useState, useMemo, useEffect, useCallback, useRef } from "react";
import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ShoppingCart, Calculator, Trash, CheckSquare, Square, Save, FolderOpen, Share2, Copy, Link, Check, X, Plus, Scissors, Camera } from "lucide-react";
import { ManualCardEntry } from "@/components/ManualCardEntry";
import { CardPhotoScanner } from "@/components/CardPhotoScanner";
import { TransactionDetailsFields } from "@/components/TransactionDetailsFields";
import { createEmptyTransactionDetails } from "@/utils/transactionHelpers";
import { useApp } from "@/contexts/AppContext";
import { ConditionSelect } from "@/components/CardComponents";
import { GradingBadge } from "@/components/GradingCompanyLogo";
import { computeTcgPrice, getCardmarketAvg, getCardmarketLowest, formatCurrency, cloneForFirestore, prepareTransactionRecord, computeItemMetrics, convertCurrency, getConditionDisplayLabel } from "@/utils/cardHelpers";
import { mergePendingDeals, readPendingDealsFromStorage, updatePendingDeals } from "@/utils/pendingDealHelpers";
import { addDoc, onSnapshot, getDocFromServer, runTransaction } from "firebase/firestore";
import { workspaceCollection as collection, workspaceDoc as doc } from "@/utils/workspaceFirestore";
import { toast } from "@/components/ui/Toaster";

/**
 * Deal Calculator Page (Vendor Toolkit)
 * Plan deals that can finish as purchases, trades, or trades with cash.
 */

// Percent select component
function PercentSelect({ value, onChange, className = "" }) {
  return (
    <select
      className={`rounded-md border px-2 py-1 ${className}`}
      value={value}
      onChange={(e) => onChange(Number(e.target.value))}
    >
      {[40, 50, 60, 70, 75, 80, 85, 90, 95, 100, 105, 110, 115, 120].map((p) => (
        <option key={p} value={p}>
          {p}%
        </option>
      ))}
    </select>
  );
}

function createOperationId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  return `${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

export function BuyCalculator() {
  const { user, db, buyItems, setBuyItems, tradeItems, setTradeItems, currency, secondaryCurrency, collectionItems, setCollectionItems, triggerQuickAddFeedback, userProfile } = useApp();
  const [buyDefaultPct, setBuyDefaultPct] = useState(userProfile?.defaultBuyPct || 70);
  const [selectedIds, setSelectedIds] = useState(new Set());
  const [pendingDeals, setPendingDeals] = useState([]);
  const [savingPending, setSavingPending] = useState(false);
  const [isCompletingDeal, setIsCompletingDeal] = useState(false);
  const [showPendingModal, setShowPendingModal] = useState(false);
  const [buyCurrency, setBuyCurrency] = useState(currency); // Currency for purchase input
  const [showInventoryModal, setShowInventoryModal] = useState(false);
  const [selectedInventoryIds, setSelectedInventoryIds] = useState(new Set());
  const [negotiatedTotal, setNegotiatedTotal] = useState("");
  const [outgoingTerms, setOutgoingTerms] = useState({});
  const [review, setReview] = useState(null);
  const loadedPending = useRef(new Map());
  const posting = useRef(false);
  const recoveryKey = user?.uid ? workspaceStorageKey(`rafchu-counter-receipt-${user.uid}`) : null;

  const [inventorySearchQuery, setInventorySearchQuery] = useState("");
  const [cashAmount, setCashAmount] = useState("");
  const [cashCurrency, setCashCurrency] = useState(secondaryCurrency || currency);
  const [cashDirection, setCashDirection] = useState("in"); // "in" = receiving cash, "out" = paying cash
  const [transactionDetails, setTransactionDetails] = useState(() => createEmptyTransactionDetails());
  
  // Share buy offer state
  const [showShareModal, setShowShareModal] = useState(false);
  const [sharedValues, setSharedValues] = useState(null);
  const [shareLink, setShareLink] = useState("");
  const [shareLoading, setShareLoading] = useState(false);
  const [copiedText, setCopiedText] = useState(false);
  const [copiedLink, setCopiedLink] = useState(false);
  
  // Manual card entry state
  const [showManualEntry, setShowManualEntry] = useState(false);
  const [showCardScanner, setShowCardScanner] = useState(false);

  // Sorting state
  const [buySortBy, setBuySortBy] = useState("addedAt");
  const [buySortDir, setBuySortDir] = useState("desc");

  // Threshold percentage state
  const [thresholdPrice, setThresholdPrice] = useState("");
  const [thresholdPct, setThresholdPct] = useState(60);

  // Split offer state
  const [showSplitModal, setShowSplitModal] = useState(false);
  const [splitShareLinks, setSplitShareLinks] = useState({});
  const [splitCopied, setSplitCopied] = useState({});
  const [splitShareLoading, setSplitShareLoading] = useState({});
  const importedLegacyTradeItems = useRef(false);
  const pendingMigrationUid = useRef(null);


  useEffect(() => {
    loadedPending.current.clear();
    setReview(null);
    if (!recoveryKey) return;
    try {
      const recovered = JSON.parse(sessionStorage.getItem(recoveryKey));
      if (recovered?.uid !== user.uid || !recovered?.id) return;
      setReview(recovered);
      const editor = recovered.editor;
      if (editor) {
        setBuyItems(prev => [...prev.filter(item => !recovered.selectedIds.includes(item.entryId)), ...editor.incoming]);
        setSelectedIds(new Set(recovered.selectedIds));
        setBuyCurrency(recovered.transaction.originalCurrency);
        setNegotiatedTotal(editor.negotiated);
        setTransactionDetails(editor.details);
        setSelectedInventoryIds(new Set(recovered.before.map(item => item.entryId)));
        setOutgoingTerms(editor.outgoingTerms);
        setCashAmount(editor.cashAmount);
        setCashCurrency(editor.cashCurrency);
        setCashDirection(editor.cashDirection);
        setShowInventoryModal(recovered.transaction.type === "trade");
        for (const { expected } of recovered.pending || []) loadedPending.current.set(expected.id, expected);
      }
    } catch { /* The browser may have no readable recovery record. */ }
  }, [recoveryKey, user?.uid, setBuyItems]);

  // Load default percentage from user profile
  useEffect(() => {
    if (userProfile?.defaultBuyPct != null) {
      setBuyDefaultPct(userProfile.defaultBuyPct);
    }
  }, [userProfile?.defaultBuyPct]);

  useEffect(() => {
    const validCashCurrencies = new Set([currency, secondaryCurrency].filter(Boolean));
    if (!validCashCurrencies.has(cashCurrency)) {
      setCashCurrency(secondaryCurrency || currency);
    }
  }, [currency, secondaryCurrency, cashCurrency]);

  useEffect(() => {
    if (importedLegacyTradeItems.current || tradeItems.length === 0) return;
    importedLegacyTradeItems.current = true;

    const now = Date.now();
    const migratedItems = tradeItems.map((item, index) => ({
      ...item,
      entryId: item.entryId || `${item.baseId || item.id || "deal"}-deal-${now}-${index}-${Math.random().toString(36).slice(2, 7)}`,
      baseId: item.baseId || item.id,
      quantity: item.quantity || 1,
      buyPct: item.buyPct ?? item.tradePct ?? buyDefaultPct,
      addedAt: item.addedAt || now,
    }));

    setBuyItems(prev => [...prev, ...migratedItems]);
    setTradeItems([]);
    triggerQuickAddFeedback(`Moved ${migratedItems.length} trade item${migratedItems.length !== 1 ? 's' : ''} into Deal Calculator`);
  }, [tradeItems, setBuyItems, setTradeItems, buyDefaultPct, triggerQuickAddFeedback]);

  // Helper function to save pending deals to Firestore
  const savePendingDealsToFirestore = useCallback(async (change) => {
    if (!user?.uid || !db) return {};
    try {
      const ref = doc(db, "pendingDeals", user.uid);
      const deals = await runTransaction(db, async tx => {
        const snapshot = await tx.get(ref);
        const updated = updatePendingDeals(snapshot.data() || {}, change, buyDefaultPct);
        tx.set(ref, { buyDeals: cloneForFirestore(updated), tradeDeals: [], pendingDealsUpdatedAt: Date.now() }, { merge: true });
        return updated;
      });
      return { synced: true, deals };
    } catch (error) {
      // Only an unsynced new draft may be queued locally. A rejected delete or
      // concurrent edit must leave the cloud record and editable input intact.
      if (change.add && !change.expected && ["unavailable", "deadline-exceeded"].includes(error.code)) {
        try {
          const local = readPendingDealsFromStorage(localStorage, user.uid);
          const queued = mergePendingDeals([local.buyDeals, [change.add]], buyDefaultPct);
          localStorage.setItem(workspaceStorageKey(`buy_pending_${user.uid}`), JSON.stringify(queued));
          pendingMigrationUid.current = null;
          return { savedLocally: true };
        } catch { /* Report the original save failure below. */ }
      }
      return { error };
    }
  }, [db, user?.uid, buyDefaultPct]);

  // Load pending deals from Firestore (real-time sync across devices)
  useEffect(() => {
    if (!user?.uid || !db) return;

    const docRef = doc(db, "pendingDeals", user.uid);
    
    // Use onSnapshot for real-time sync across devices
    pendingMigrationUid.current = null;
    const unsubscribe = onSnapshot(docRef, (snapshot) => {
      const data = snapshot.exists() ? snapshot.data() : {};
      const localDeals = readPendingDealsFromStorage(localStorage, user.uid);
      const mergedDeals = mergePendingDeals([
        data.buyDeals,
        data.tradeDeals,
        localDeals.buyDeals,
        localDeals.tradeDeals,
      ], buyDefaultPct);
      setPendingDeals(mergedDeals);

      const hasLegacyOrLocalDeals = Boolean(
        data.tradeDeals?.length || localDeals.buyDeals.length || localDeals.tradeDeals.length
      );
      const remoteBuyDeals = mergePendingDeals([data.buyDeals], buyDefaultPct);
      const remoteNeedsNormalization = JSON.stringify(remoteBuyDeals) !== JSON.stringify(mergedDeals);

      if (pendingMigrationUid.current !== user.uid && (hasLegacyOrLocalDeals || remoteNeedsNormalization)) {
        pendingMigrationUid.current = user.uid;
        runTransaction(db, async tx => {
          const current = (await tx.get(docRef)).data() || {};
          const migrated = mergePendingDeals([current.buyDeals, current.tradeDeals, localDeals.buyDeals, localDeals.tradeDeals], buyDefaultPct);
          tx.set(docRef, { buyDeals: cloneForFirestore(migrated), tradeDeals: [], pendingDealsMigratedAt: Date.now() }, { merge: true });
        }).then(() => {
          try {
            localStorage.removeItem(workspaceStorageKey(`buy_pending_${user.uid}`));
            localStorage.removeItem(workspaceStorageKey(`trade_pending_${user.uid}`));
          } catch {
            // The remote copy is saved even if browser storage is unavailable.
          }
          if (hasLegacyOrLocalDeals) {
            triggerQuickAddFeedback(`Recovered ${mergedDeals.length} pending deal${mergedDeals.length === 1 ? "" : "s"}`);
          }
        }).catch((error) => {
          console.error("Failed to migrate pending deals:", error);
          pendingMigrationUid.current = null;
        });
      }
    }, (error) => {
      console.error("Failed to load pending deals:", error);
      try {
        const localDeals = readPendingDealsFromStorage(localStorage, user.uid);
        setPendingDeals(mergePendingDeals([
          localDeals.buyDeals,
          localDeals.tradeDeals,
        ], buyDefaultPct));
      } catch (e) {
        console.error("localStorage fallback also failed:", e);
      }
    });

    return () => unsubscribe();
  }, [user, db, buyDefaultPct, triggerQuickAddFeedback]);

  const removeFromBuy = (entryId) => {
    if (selectedIds.has(entryId)) setNegotiatedTotal("");
    setBuyItems((prev) => prev.filter((item) => item.entryId !== entryId));
    setSelectedIds(prev => {
      const newSet = new Set(prev);
      newSet.delete(entryId);
      return newSet;
    });
  };

  const updateBuyCondition = (entryId, condition) =>
    setBuyItems((prev) =>
      prev.map((item) => (item.entryId === entryId ? { ...item, condition } : item)),
    );

  const updateBuyQuantity = (entryId, quantity) => {
    const qty = Math.max(1, Math.floor(Number(quantity)) || 1);
    setBuyItems((prev) =>
      prev.map((item) => (item.entryId === entryId ? { ...item, quantity: qty } : item)),
    );
  };

  const updateBuyPct = (entryId, pct) => {
    const next = Math.max(40, Math.min(120, pct));
    setBuyItems((prev) =>
      prev.map((item) => (item.entryId === entryId ? { ...item, buyPct: next } : item)),
    );
  };

  const updateOverrideValue = (entryId, value) =>
    setBuyItems((prev) =>
      prev.map((i) => (i.entryId === entryId ? { ...i, overrideValue: value === "" ? null : parseFloat(value) } : i)),
    );

  const clearBuyList = () => {
    setNegotiatedTotal("");
    setBuyItems([]);
    setSelectedIds(new Set());
  };

  const toggleSelection = (entryId) => {
    setNegotiatedTotal("");
    setSelectedIds(prev => {
      const newSet = new Set(prev);
      if (newSet.has(entryId)) {
        newSet.delete(entryId);
      } else {
        newSet.add(entryId);
      }
      return newSet;
    });
  };

  const toggleSelectAll = () => {
    setNegotiatedTotal("");
    if (selectedIds.size === buyItems.length) {
      setSelectedIds(new Set());
    } else {
      setSelectedIds(new Set(buyItems.map(it => it.entryId)));
    }
  };

  const handleBuyDefaultChange = (pct) => {
    const next = Math.max(40, Math.min(120, pct));
    setBuyDefaultPct(next);
    setBuyItems((prev) => prev.map((item) => ({ ...item, buyPct: next })));
  };

  const handleApplyThreshold = () => {
    const threshold = parseFloat(thresholdPrice);
    if (!threshold || threshold <= 0) {
      triggerQuickAddFeedback("Please enter a valid price threshold.");
      return;
    }
    let count = 0;
    setBuyItems(prev => prev.map(item => {
      let marketPrice = 0;
      if (item.isGraded && item.gradedPrice) {
        const src = item.gradedPriceCurrency || 'USD';
        marketPrice = convertCurrency(parseFloat(item.gradedPrice), currency, src);
      } else if (item.isManualEntry && item.manualPrice) {
        const src = item.manualPriceCurrency || 'USD';
        marketPrice = convertCurrency(parseFloat(item.manualPrice), currency, src);
      } else {
        const tcg = computeTcgPrice(item, item.condition, currency);
        const cmAvg = getCardmarketAvg(item, item.condition, currency) || 0;
        const cmLow = getCardmarketLowest(item, item.condition, currency) || 0;
        const valid = [tcg, cmAvg, cmLow].filter(p => p > 0);
        marketPrice = valid.length > 0 ? Math.min(...valid) : 0;
      }
      if (marketPrice > 0 && marketPrice < threshold) {
        count++;
        return { ...item, buyPct: thresholdPct };
      }
      return item;
    }));
    triggerQuickAddFeedback(`Updated ${count} card${count !== 1 ? 's' : ''} to ${thresholdPct}%`);
  };

  const calculateItemValue = useCallback((item) => {
    const qty = item.quantity || 1;
    const pct = (item.buyPct ?? buyDefaultPct) / 100;
    
    // For graded cards, use graded price
    if (item.isGraded && item.gradedPrice) {
      // gradedPriceCurrency tells us what currency the price was entered in
      // API-fetched graded prices are in USD, manual entries use user's currency
      const sourceCurrency = item.gradedPriceCurrency || 'USD';
      const gradedPriceInCurrency = convertCurrency(parseFloat(item.gradedPrice), currency, sourceCurrency);
      const gradedValue = gradedPriceInCurrency * pct;
      const finalUnit = item.overrideValue ?? gradedValue;
      const finalTotal = finalUnit * qty;
      return { graded: gradedValue, finalUnit, finalTotal, qty, isGraded: true };
    }
    
    // For manual cards with manual price (not graded), use that price
    if (item.isManualEntry && item.manualPrice) {
      const sourceCurrency = item.manualPriceCurrency || 'USD';
      const manualPriceInCurrency = convertCurrency(parseFloat(item.manualPrice), currency, sourceCurrency);
      const manualValue = manualPriceInCurrency * pct;
      const finalUnit = item.overrideValue ?? manualValue;
      const finalTotal = finalUnit * qty;
      return { tcg: manualValue, cmAvg: manualValue, cmLowest: manualValue, suggested: manualValue, finalUnit, finalTotal, qty, isGraded: false };
    }
    
    // For ungraded cards, use market prices
    const tcgBase = computeTcgPrice(item, item.condition, currency);
    const cmAvgBase = getCardmarketAvg(item, item.condition, currency) || 0;
    const cmLowBase = getCardmarketLowest(item, item.condition, currency) || 0;

    const tcg = tcgBase * pct;
    const cmAvg = cmAvgBase * pct;
    const cmLowest = cmLowBase * pct;
    
    let suggested = 0;
    if (tcg > 0 || cmAvg > 0 || cmLowest > 0) {
      const validPrices = [tcg, cmAvg, cmLowest].filter(p => p > 0);
      suggested = validPrices.length > 0 ? Math.min(...validPrices) : 0;
    }
    
    const finalUnit = item.overrideValue ?? suggested;
    const finalTotal = finalUnit * qty;

    return { tcg, cmAvg, cmLowest, suggested, finalUnit, finalTotal, qty, isGraded: false };
  }, [buyDefaultPct, currency]);

  const buyTotals = useMemo(() => {
    return buyItems.reduce(
      (acc, item) => {
        const values = calculateItemValue(item);
        if (values.isGraded) {
          // For graded cards, only accumulate final value
          acc.finalValue += values.finalTotal;
        } else {
          // For ungraded cards, accumulate all values
          acc.tcgMarket += values.tcg * values.qty;
          acc.cmAvg += values.cmAvg * values.qty;
          acc.cmLowest += values.cmLowest * values.qty;
          acc.finalValue += values.finalTotal;
        }
        return acc;
      },
      { tcgMarket: 0, cmAvg: 0, cmLowest: 0, finalValue: 0 },
    );
  }, [buyItems, calculateItemValue]);

  const selectedTotals = useMemo(() => {
    const selectedItems = buyItems.filter(it => selectedIds.has(it.entryId));
    return selectedItems.reduce(
      (acc, item) => {
        const values = calculateItemValue(item);
        if (values.isGraded) {
          acc.finalValue += values.finalTotal;
        } else {
          acc.tcgMarket += values.tcg * values.qty;
          acc.cmAvg += values.cmAvg * values.qty;
          acc.cmLowest += values.cmLowest * values.qty;
          acc.finalValue += values.finalTotal;
        }
        return acc;
      },
      { tcgMarket: 0, cmAvg: 0, cmLowest: 0, finalValue: 0 },
    );
  }, [buyItems, selectedIds, calculateItemValue]);

  const sortedBuyItems = useMemo(() => {
    const direction = buySortDir === "desc" ? -1 : 1;
    const getValue = (item) => {
      const values = calculateItemValue(item);
      switch (buySortBy) {
        case "price_suggested":
          return values.isGraded ? (values.graded || 0) : (values.suggested || 0);
        case "price_tcg":
          return values.tcg || 0;
        case "price_cm":
          return values.cmAvg || 0;
        case "addedAt":
        default:
          return item.addedAt || 0;
      }
    };
    return [...buyItems].sort((a, b) => {
      const av = getValue(a);
      const bv = getValue(b);
      if (av === bv) return 0;
      return av > bv ? direction : -direction;
    });
  }, [buyItems, buySortBy, buySortDir, calculateItemValue]);

  const groupedBuyItems = useMemo(() => {
    const groups = new Map();
    sortedBuyItems.forEach(item => {
      const pct = item.buyPct ?? buyDefaultPct;
      if (!groups.has(pct)) groups.set(pct, []);
      groups.get(pct).push(item);
    });
    return Array.from(groups.entries())
      .sort(([a], [b]) => a - b)
      .map(([pct, items]) => {
        const total = items.reduce((sum, item) => {
          const values = calculateItemValue(item);
          return sum + (values.finalTotal ?? values.finalValue ?? 0);
        }, 0);
        return { pct, items, total };
      });
  }, [sortedBuyItems, buyDefaultPct, calculateItemValue]);

  const hasMultipleTiers = groupedBuyItems.length > 1;

  const buildReview = type => {
    const selected = buyItems.filter(item => selectedIds.has(item.entryId));
    if (selected.length !== selectedIds.size) throw new Error("The incoming card selection changed. Review the current deal.");
    const outgoing = type === "trade" ? collectionItems.filter(item => selectedInventoryIds.has(item.entryId)).map(item => ({
      item, quantity: outgoingTerms[item.entryId]?.quantity ?? 1, unitAmount: outgoingTerms[item.entryId]?.amount,
    })) : [];
    if (type === "trade" && outgoing.length !== selectedInventoryIds.size) throw new Error("An outgoing card has left inventory. Reopen the stock picker.");
    const pending = [...loadedPending.current.values()].map(expected => ({
      expected, selectedIds: expected.items.filter(item => selectedIds.has(item.entryId)).map(item => item.entryId),
    })).filter(group => group.selectedIds.length);
    return reviewCounterDeal({
      id: `deal-${type}-${createOperationId()}`, uid: user.uid, type, currency, inputCurrency: buyCurrency,
      incoming: selected.map(item => {
        const values = calculateItemValue(item);
        const market = item.isGraded && item.gradedPrice ? convertCurrency(item.gradedPrice, currency, item.gradedPriceCurrency || "USD")
          : item.isManualEntry && item.manualPrice ? convertCurrency(item.manualPrice, currency, item.manualPriceCurrency || "USD")
          : (values.suggested || 0) / ((item.buyPct ?? buyDefaultPct) / 100);
        return { item, market, offer: values.finalUnit };
      }),
      outgoing, negotiated: negotiatedTotal, cashDirection, cashAmount, cashCurrency, details: transactionDetails,
      now: Date.now(), pending,
    });
  };
  const openReview = type => {
    if (!user?.uid || !db || isCompletingDeal) return;
    try {
      const next = buildReview(type);
      const prepared = prepareTransactionRecord(db, user.uid, next.transaction, { id: next.id });
      setReview(cloneForFirestore({ ...next, transaction: prepared.payload, editor: {
        incoming: buyItems.filter(item => selectedIds.has(item.entryId)), details: transactionDetails,
        negotiated: negotiatedTotal, outgoingTerms, cashAmount, cashCurrency, cashDirection,
      } }));
    } catch (error) { toast.error(error.message); }
  };

  const postReview = async () => {
    if (!review || review.uid !== user?.uid || posting.current) return;
    posting.current = true;
    setIsCompletingDeal(true);
    try {
      const ref = doc(db, "transactions", user.uid, "entries", review.id);
      const submitted = { ...review, attempted: true };
      try { sessionStorage.setItem(recoveryKey, JSON.stringify(submitted)); }
      catch { throw new Error("This browser could not save the receipt reference. Free up browser storage before confirming."); }
      setReview(submitted);
      const inventory = await saveItemChanges(doc(db, "collections", user.uid), review.before,
        [...review.remaining, ...review.received], {}, {
          id: review.id, ref, payload: review.transaction, agreement: review, pendingId: review.pending?.[0]?.expected?.id,
        });
      setCollectionItems(inventory);
      setBuyItems(prev => prev.filter(item => !review.selectedIds.includes(item.entryId)));
      setSelectedIds(new Set());
      for (const { expected, selectedIds: consumed } of review.pending || []) {
        const items = expected.items.filter(item => !consumed.includes(item.entryId));
        if (items.length) loadedPending.current.set(expected.id, { ...expected, items, revision: Number(expected.revision || 0) + 1 });
        else loadedPending.current.delete(expected.id);
      }
      setShowInventoryModal(false);
      setSelectedInventoryIds(new Set());
      setOutgoingTerms({});
      setCashAmount("");
      setNegotiatedTotal("");
      setReview(null);
      try { sessionStorage.removeItem(recoveryKey); } catch { /* A replay retrieves the recorded receipt. */ }
      triggerQuickAddFeedback(`Recorded ${review.transaction.type === "buy" ? "purchase" : "trade"} · ${review.received.length} incoming copies`);
    } catch (error) { toast.error(error.message || "The receipt could not be confirmed. Retry this review."); }
    finally { posting.current = false; setIsCompletingDeal(false); }
  };
  const editReview = async () => {
    if (posting.current) return;
    try {
      if (review.attempted) {
        setIsCompletingDeal(true);
        const receipt = await getDocFromServer(doc(db, "transactions", user.uid, "entries", review.id));
        if (receipt.exists()) { await postReview(); return; }
        sessionStorage.removeItem(recoveryKey);
      }
      setReview(null);
    } catch (error) { toast.error(`Check the original receipt before editing: ${error.message}`); }
    finally { setIsCompletingDeal(false); }
  };

  const handleSaveAsPending = async () => {
    if (savingPending) return;
    if (selectedIds.size === 0) {
      toast.info("Please select cards to save as pending.");
      return;
    }

    const sources = [...loadedPending.current.values()].filter(deal => deal.items.some(item => selectedIds.has(item.entryId)));
    const expected = sources[0];
    if (sources.length > 1 || expected?.items.some(item => !selectedIds.has(item.entryId))) {
      toast.info("Select all lines from one saved draft to update it. You can complete a partial purchase or trade separately.");
      return;
    }
    if (!expected && pendingDeals.length >= 5) {
      toast.info("Complete or delete a pending deal before saving another.");
      return;
    }
    const description = expected?.description || prompt("Enter a description for this deal (max 20 characters):");
    if (!description) {
      return; // User cancelled or entered empty string
    }

    const trimmedDescription = description.trim().slice(0, 20);

    const selectedItems = buyItems.filter(it => selectedIds.has(it.entryId));
    const newDeal = {
      ...expected, id: expected?.id || createOperationId(), revision: Number(expected?.revision || 0) + 1,
      date: new Date().toISOString(),
      description: trimmedDescription,
      items: selectedItems,
      totalValue: selectedTotals.finalValue, negotiatedTotal, negotiatedCurrency: buyCurrency,
      details: transactionDetails, tradeTerms: { outgoing: [...selectedInventoryIds], terms: outgoingTerms, cashDirection, cashAmount, cashCurrency },
    };

    const updated = [...pendingDeals.filter(deal => deal.id !== newDeal.id), newDeal];
    setSavingPending(true);
    const result = await savePendingDealsToFirestore({ id: newDeal.id, add: newDeal, expected });
    setSavingPending(false);

    if (!result.synced && !result.savedLocally) {
      toast.error(result.error?.message || "Pending deal could not be saved. Your current cards are still here.");
      return;
    }

    setPendingDeals(result.deals || updated);

    // Remove saved items from current list
    setBuyItems(prev => prev.filter(it => !selectedIds.has(it.entryId)));
    setSelectedIds(new Set());

    setNegotiatedTotal("");
    loadedPending.current.delete(newDeal.id);
    setShowInventoryModal(false);
    setSelectedInventoryIds(new Set());
    setOutgoingTerms({});
    setCashAmount("");
    if (result.synced) {
      triggerQuickAddFeedback(`Pending deal synced! (${selectedItems.length} cards)`);
    } else {
      toast.info("Saved on this device. It will sync when Firestore is available.");
    }
  };

  const handleLoadPending = (deal) => {
    setBuyItems((prev) => {
      const loadedIds = new Set(deal.items.map(item => item.entryId));
      return [...prev.filter(item => !loadedIds.has(item.entryId)), ...deal.items];
    });
    loadedPending.current.set(deal.id, deal);
    setSelectedInventoryIds(new Set(deal.tradeTerms?.outgoing || []));
    setOutgoingTerms(deal.tradeTerms?.terms || {});
    setCashAmount(deal.tradeTerms?.cashAmount || "");
    setCashCurrency(deal.tradeTerms?.cashCurrency || secondaryCurrency || currency);
    setCashDirection(deal.tradeTerms?.cashDirection || "in");
    setSelectedIds(new Set(deal.items.map(item => item.entryId)));
    setNegotiatedTotal(deal.negotiatedTotal ?? "");
    setBuyCurrency(deal.negotiatedCurrency || currency);
    setTransactionDetails({ ...createEmptyTransactionDetails(), ...deal.details });
    setShowPendingModal(false);
    triggerQuickAddFeedback(`Loaded ${deal.items.length} cards from pending deal`);
  };

  const handleDeletePending = async (dealId) => {
    if (savingPending) return;
    const updated = pendingDeals.filter(d => d.id !== dealId);
    setSavingPending(true);
    const result = await savePendingDealsToFirestore({ id: dealId, remove: pendingDeals.find(deal => deal.id === dealId) });
    setSavingPending(false);
    if (!result.synced && !result.savedLocally) {
      toast.error(result.error?.message || "Pending deal could not be deleted. Please try again.");
      return;
    }
    setPendingDeals(result.deals || updated);
    loadedPending.current.delete(dealId);
    triggerQuickAddFeedback(result.synced ? "Pending deal deleted" : "Pending deal deleted on this device");
  };

  // Handle manual card entry
  const handleManualCardAdd = useCallback((manualCard) => {
    // Add the manual card to the buy calculator
    const buyItem = {
      entryId: `${manualCard.id}-buy-${Date.now()}`,
      baseId: manualCard.id,
      name: manualCard.name,
      set: manualCard.set,
      number: manualCard.number,
      rarity: manualCard.rarity,
      language: manualCard.language,
      isJapanese: manualCard.isJapanese,
      image: manualCard.image,
      condition: 'NM',
      quantity: 1,
      buyPct: buyDefaultPct,
      addedAt: Date.now(),
      isManualEntry: true,
      // Manual price handling
      manualPrice: manualCard.manualPrice,
      manualPriceCurrency: manualCard.manualPriceCurrency,
      // Graded card fields
      isGraded: manualCard.isGraded,
      gradingCompany: manualCard.gradingCompany,
      grade: manualCard.grade,
      gradedPrice: manualCard.gradedPrice,
      gradedPriceCurrency: manualCard.gradedPriceCurrency,
      notes: manualCard.notes,
    };
    
    setBuyItems(prev => [...prev, buyItem]);
    setShowManualEntry(false);
    triggerQuickAddFeedback(`"${manualCard.name}" added to buy calculator`);
  }, [buyDefaultPct, setBuyItems, triggerQuickAddFeedback]);

  const handleScannedCardsAdd = useCallback((scannedCards) => {
    const newItems = scannedCards.map((card) => ({
      ...card,
      entryId: `${card.id}-buy-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      baseId: card.id,
      name: card.name,
      set: card.set,
      number: card.number,
      rarity: card.rarity,
      image: card.image,
      prices: card.prices || {},
      condition: card.condition || 'NM',
      quantity: card.quantity || 1,
      buyPct: buyDefaultPct,
      addedAt: Date.now(),
      isManualEntry: card.isManualEntry || false,
      manualPrice: card.manualPrice,
      manualPriceCurrency: card.manualPriceCurrency,
      isGraded: card.isGraded || false,
      gradingCompany: card.gradingCompany,
      grade: card.grade,
      gradedPrice: card.gradedPrice,
      gradedPriceCurrency: card.gradedPriceCurrency,
      notes: card.notes || "",
    }));
    setBuyItems(prev => [...prev, ...newItems]);
    triggerQuickAddFeedback(`${newItems.length} card${newItems.length !== 1 ? 's' : ''} added from scan`);
  }, [buyDefaultPct, setBuyItems, triggerQuickAddFeedback]);

  const formatPrice = (amount) => formatCurrency(amount, currency);

  // Dual-currency formatter: primary + secondary in parentheses
  const formatDual = (amount) => {
    const primary = formatCurrency(amount, currency);
    if (!secondaryCurrency || secondaryCurrency === currency) return primary;
    const converted = convertCurrency(amount, secondaryCurrency, currency);
    return `${primary} (${formatCurrency(converted, secondaryCurrency)})`;
  };

  // Generate text summary for sharing
  const generateTextSummary = useCallback(() => {
    const selectedItems = buyItems.filter(it => selectedIds.has(it.entryId));
    if (selectedItems.length === 0) return "";
    
    const vendorName = isIidaWorkspace() ? "Iida" : userProfile?.username || userProfile?.displayName || "Buyer";
    let summary = `💰 Cash Offer from ${vendorName}\n`;
    summary += `━━━━━━━━━━━━━━━━━━━━━━\n\n`;
    summary += `📦 Cards I want to buy (${selectedItems.length}):\n\n`;
    
    const fmtDualText = (amount) => {
      const primary = formatCurrency(amount, currency);
      if (!secondaryCurrency || secondaryCurrency === currency) return primary;
      const converted = convertCurrency(amount, secondaryCurrency, currency);
      return `${primary} (${formatCurrency(converted, secondaryCurrency)})`;
    };
    
    selectedItems.forEach((item, index) => {
      const values = calculateItemValue(item);
      const conditionLabel = getConditionDisplayLabel(item.condition || "NM");
      const qty = item.quantity || 1;
      
      if (item.isGraded) {
        summary += `${index + 1}. ${item.name}${qty > 1 ? ` (x${qty})` : ''}\n`;
        summary += `   ${item.set} #${item.number}\n`;
        summary += `   [${item.gradingCompany} ${item.grade}]\n`;
        summary += `   💵 Cash Offer: ${fmtDualText(sharedValues?.lines[item.entryId] ?? values.finalTotal)}\n\n`;
      } else {
        summary += `${index + 1}. ${item.name}${qty > 1 ? ` (x${qty})` : ''}\n`;
        summary += `   ${item.set} #${item.number}\n`;
        summary += `   📋 Condition: ${conditionLabel}\n`;
        summary += `   💵 Cash Offer: ${fmtDualText(sharedValues?.lines[item.entryId] ?? values.finalTotal)}\n\n`;
      }
    });
    
    summary += `━━━━━━━━━━━━━━━━━━━━━━\n`;
    summary += `💵 Total Cash Offer: ${fmtDualText(sharedValues?.total ?? selectedTotals.finalValue)}\n`;
    summary += `━━━━━━━━━━━━━━━━━━━━━━\n\n`;
    summary += `Interested in selling? Contact ${vendorName}!`;
    
    return summary;
  }, [buyItems, selectedIds, selectedTotals, userProfile, currency, secondaryCurrency, sharedValues, calculateItemValue]);

  // Copy text summary to clipboard
  const handleCopyTextSummary = async () => {
    const summary = generateTextSummary();
    try {
      await navigator.clipboard.writeText(summary);
      setCopiedText(true);
      setTimeout(() => setCopiedText(false), 2000);
    } catch (err) {
      console.error("Failed to copy:", err);
      toast.error("Failed to copy to clipboard");
    }
  };

  // Generate shareable link by saving to Firestore
  const handleGenerateShareLink = async () => {
    if (!user || !db) {
      toast.error("Please sign in to generate a share link.");
      return;
    }
    
    setShareLoading(true);
    try {
      const selectedItems = buyItems.filter(it => selectedIds.has(it.entryId));
      
      // Prepare items for storage (remove unnecessary data)
      const shareItems = selectedItems.map(item => {
        const values = calculateItemValue(item);
        return {
          name: item.name,
          set: item.set,
          number: item.number,
          rarity: item.rarity,
          condition: item.condition,
          image: item.image || item.imageUrl || null,
          cashOffer: sharedValues?.lines[item.entryId] ?? values.finalTotal,
          buyPct: item.buyPct ?? buyDefaultPct,
          quantity: item.quantity || 1,
          isGraded: item.isGraded || false,
          gradingCompany: item.gradingCompany || null,
          grade: item.grade || null,
        };
      });
      
      // Save to Firestore
      const buyOffer = {
        type: "buy", // Distinguish from trade offers
        vendorId: user.uid,
        vendorName: isIidaWorkspace() ? "Iida" : userProfile?.username || userProfile?.displayName || "Buyer",
        vendorAvatar: userProfile?.photoURL || null,
        items: shareItems,
        totalValue: sharedValues?.total ?? selectedTotals.finalValue,
        currency: currency,
        secondaryCurrency: secondaryCurrency || null,
        createdAt: Date.now(),
        expiresAt: Date.now() + (24 * 60 * 60 * 1000), // 24 hours expiry
      };
      
      const docRef = await addDoc(collection(db, "tradeOffers"), buyOffer);
      const link = workspaceOfferLink(window.location.origin, docRef.id, user.uid);
      setShareLink(link);
      
    } catch (err) {
      console.error("Failed to generate share link:", err);
      toast.error("Failed to generate share link. Please try again.");
    } finally {
      setShareLoading(false);
    }
  };

  // Copy share link to clipboard
  const handleCopyShareLink = async () => {
    try {
      await navigator.clipboard.writeText(shareLink);
      setCopiedLink(true);
      setTimeout(() => setCopiedLink(false), 2000);
    } catch (err) {
      console.error("Failed to copy:", err);
      toast.error("Failed to copy to clipboard");
    }
  };

  // Open share modal
  const handleOpenShareModal = () => {
    if (selectedIds.size === 0) {
      toast.info("Please select cards to share.");
      return;
    }
    try {
      if (negotiatedTotal !== "") {
        const { transaction, selectedIds: ids } = buildReview("buy");
        setSharedValues({ total: transaction.totalValue, lines: Object.fromEntries(ids.map((id, i) => [id, transaction.itemsIn[i].totalCost])) });
      } else setSharedValues(null);
    } catch (error) { toast.error(error.message); return; }
    setShareLink(""); // Reset link
    setCopiedText(false);
    setCopiedLink(false);
    setShowShareModal(true);
  };

  // --- Split offer helpers ---
  const handleOpenSplitModal = () => {
    setSplitShareLinks({});
    setSplitCopied({});
    setSplitShareLoading({});
    setShowSplitModal(true);
  };

  const generateTextSummaryForItems = useCallback((items) => {
    if (items.length === 0) return "";
    const vendorName = isIidaWorkspace() ? "Iida" : userProfile?.username || userProfile?.displayName || "Buyer";
    let summary = `💰 Cash Offer from ${vendorName}\n`;
    summary += `━━━━━━━━━━━━━━━━━━━━━━\n\n`;
    summary += `📦 Cards in this offer (${items.length}):\n\n`;
    const fmtDualText = (amount) => {
      const primary = formatCurrency(amount, currency);
      if (!secondaryCurrency || secondaryCurrency === currency) return primary;
      const converted = convertCurrency(amount, secondaryCurrency, currency);
      return `${primary} (${formatCurrency(converted, secondaryCurrency)})`;
    };
    let totalValue = 0;
    items.forEach((item, index) => {
      const values = calculateItemValue(item);
      const conditionLabel = getConditionDisplayLabel(item.condition || "NM");
      const qty = item.quantity || 1;
      const itemTotal = values.finalTotal ?? values.finalValue ?? 0;
      totalValue += itemTotal;
      if (item.isGraded) {
        summary += `${index + 1}. ${item.name}${qty > 1 ? ` (x${qty})` : ''}\n`;
        summary += `   ${item.set} #${item.number}\n`;
        summary += `   [${item.gradingCompany} ${item.grade}]\n`;
        summary += `   💵 Cash Offer: ${fmtDualText(itemTotal)}\n\n`;
      } else {
        summary += `${index + 1}. ${item.name}${qty > 1 ? ` (x${qty})` : ''}\n`;
        summary += `   ${item.set} #${item.number}\n`;
        summary += `   📋 Condition: ${conditionLabel}\n`;
        summary += `   💵 Cash Offer: ${fmtDualText(itemTotal)}\n\n`;
      }
    });
    summary += `━━━━━━━━━━━━━━━━━━━━━━\n`;
    summary += `💵 Total Cash Offer: ${fmtDualText(totalValue)}\n`;
    summary += `━━━━━━━━━━━━━━━━━━━━━━\n\n`;
    summary += `Interested in selling? Contact ${vendorName}!`;
    return summary;
  }, [userProfile, currency, secondaryCurrency, calculateItemValue]);

  const handleCopySplitText = async (pct, items) => {
    const text = generateTextSummaryForItems(items);
    try {
      await navigator.clipboard.writeText(text);
      setSplitCopied(prev => ({ ...prev, [pct]: 'text' }));
      setTimeout(() => setSplitCopied(prev => ({ ...prev, [pct]: null })), 2000);
    } catch {
      toast.error("Failed to copy to clipboard");
    }
  };

  const handleGenerateSplitShareLink = async (pct, items, totalValue) => {
    if (!user || !db) return;
    setSplitShareLoading(prev => ({ ...prev, [pct]: true }));
    try {
      const shareItems = items.map(item => {
        const values = calculateItemValue(item);
        return {
          name: item.name, set: item.set, number: item.number, rarity: item.rarity,
          condition: item.condition, image: item.image || item.imageUrl || null,
          cashOffer: values.finalTotal ?? values.finalValue ?? 0,
          buyPct: item.buyPct ?? buyDefaultPct, quantity: item.quantity || 1,
          isGraded: item.isGraded || false, gradingCompany: item.gradingCompany || null, grade: item.grade || null,
        };
      });
      const buyOffer = {
        type: "buy", vendorId: user.uid,
        vendorName: isIidaWorkspace() ? "Iida" : userProfile?.username || userProfile?.displayName || "Buyer",
        vendorAvatar: userProfile?.photoURL || null,
        items: shareItems, totalValue, currency,
        secondaryCurrency: secondaryCurrency || null,
        createdAt: Date.now(), expiresAt: Date.now() + (24 * 60 * 60 * 1000),
      };
      const docRef = await addDoc(collection(db, "tradeOffers"), buyOffer);
      const link = workspaceOfferLink(window.location.origin, docRef.id, user.uid);
      setSplitShareLinks(prev => ({ ...prev, [pct]: link }));
    } catch {
      toast.error("Failed to generate share link.");
    } finally {
      setSplitShareLoading(prev => ({ ...prev, [pct]: false }));
    }
  };

  const handleCopySplitLink = async (pct) => {
    try {
      await navigator.clipboard.writeText(splitShareLinks[pct]);
      setSplitCopied(prev => ({ ...prev, [pct]: 'link' }));
      setTimeout(() => setSplitCopied(prev => ({ ...prev, [pct]: null })), 2000);
    } catch {
      toast.error("Failed to copy to clipboard");
    }
  };

  const handleSaveSplitTierAsPending = async (tierItems, pct, totalValue) => {
    if (savingPending) return;
    if (pendingDeals.length >= 5) {
      toast.info("Maximum 5 pending deals allowed. Delete existing deals first.");
      return;
    }
    const desc = `${pct}% tier (${tierItems.length} cards)`;
    const newDeal = {
      id: createOperationId(),
      date: new Date().toISOString(),
      description: desc.slice(0, 20),
      items: tierItems,
      totalValue,
    };
    const updated = [...pendingDeals, newDeal];
    setSavingPending(true);
    const result = await savePendingDealsToFirestore({ id: newDeal.id, add: newDeal });
    setSavingPending(false);
    if (!result.synced && !result.savedLocally) {
      toast.error(result.error?.message || "Pending deal could not be saved. Please try again.");
      return;
    }
    setPendingDeals(result.deals || updated);
    triggerQuickAddFeedback(result.synced
      ? `Synced ${pct}% tier (${tierItems.length} cards) to pending`
      : `Saved ${pct}% tier on this device`);
  };

  const filteredInventoryItems = useMemo(() => {
    const available = collectionItems.filter(canTradeStock);
    if (!inventorySearchQuery.trim()) return available;

    const query = inventorySearchQuery.toLowerCase();
    return available.filter(item => {
      const name = (item.name || "").toLowerCase();
      const set = (item.set || "").toLowerCase();
      const number = (item.number || "").toString().toLowerCase();
      const condition = (item.condition || "").toLowerCase();
      const grade = item.isGraded ? `${item.gradingCompany} ${item.grade}`.toLowerCase() : "";

      return String(item.entryId).toLowerCase().includes(query) || name.includes(query) ||
             set.includes(query) ||
             number.includes(query) ||
             condition.includes(query) ||
             grade.includes(query);
    });
  }, [collectionItems, inventorySearchQuery]);

  const toggleInventorySelection = (entryId) => {
    setSelectedInventoryIds(prev => {
      const updated = new Set(prev);
      if (updated.has(entryId)) {
        updated.delete(entryId);
      } else {
        updated.add(entryId);
      }
      return updated;
    });
  };

  const handleSelectAllInventory = () => {
    const filteredIds = new Set(filteredInventoryItems.map(it => it.entryId));
    const allFilteredSelected = filteredInventoryItems.every(it => selectedInventoryIds.has(it.entryId));

    if (allFilteredSelected) {
      setSelectedInventoryIds(prev => {
        const newSet = new Set(prev);
        filteredIds.forEach(id => newSet.delete(id));
        return newSet;
      });
    } else {
      setSelectedInventoryIds(prev => new Set([...prev, ...filteredIds]));
    }
  };

  const handleCancelInventorySelection = () => {
    if (isCompletingDeal) return;
    setShowInventoryModal(false);
    setOutgoingTerms({});
    setSelectedInventoryIds(new Set());
    setInventorySearchQuery("");
    setCashAmount("");
    setCashCurrency(secondaryCurrency || currency);
    setCashDirection("in");
  };

  if (!user) {
    return (
      <div className="max-w-6xl mx-auto">
        <Card>
          <CardContent className="p-6 text-center">
            <p className="text-muted-foreground">Please sign in to use the Deal Calculator.</p>
          </CardContent>
        </Card>
      </div>
    );
  }

  return (
    <div className="max-w-6xl mx-auto">
      {review?.uid === user.uid && <CounterDealReview review={review} busy={isCompletingDeal} onEdit={editReview} onPost={postReview} />}
      <div className="mb-6 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <ShoppingCart className="h-8 w-8 text-blue-600" />
          <div>
            <h1 className="text-3xl font-bold">Deal Calculator</h1>
            <p className="text-muted-foreground">Vendor Toolkit · Finish as buy, trade, or mixed deal</p>
          </div>
        </div>
        <div className="flex gap-2">
          <Button
            variant="outline"
            onClick={() => setShowCardScanner(true)}
          >
            <Camera className="h-4 w-4 mr-2" />
            Scan Cards
          </Button>
          <Button
            variant="outline"
            onClick={() => setShowManualEntry(true)}
          >
            <Plus className="h-4 w-4 mr-2" />
            Manual Add
          </Button>
          <Button
            variant="outline"
            onClick={() => setShowPendingModal(true)}
            disabled={pendingDeals.length === 0}
          >
            <FolderOpen className="h-4 w-4 mr-2" />
            Pending Deals ({pendingDeals.length})
          </Button>
        </div>
      </div>

      <Card className="rounded-2xl p-4 shadow mb-4">
        <CardContent className="p-0">
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center gap-3 text-sm">
              <label className="text-sm font-semibold">Default Cash Offer %</label>
              <PercentSelect
                value={buyDefaultPct}
                onChange={handleBuyDefaultChange}
              />
              <div className="flex items-center gap-2">
                <label className="text-sm">Sort by</label>
                <select
                  className="rounded-md border px-2 py-1 text-sm"
                  value={buySortBy}
                  onChange={(e) => setBuySortBy(e.target.value)}
                >
                  <option value="addedAt">Date Added</option>
                  <option value="price_suggested">Suggested Price</option>
                  <option value="price_tcg">Price (TCG)</option>
                  <option value="price_cm">Price (Market Avg)</option>
                </select>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setBuySortDir(prev => prev === "desc" ? "asc" : "desc")}
                >
                  {buySortDir === "desc" ? "↓" : "↑"}
                </Button>
              </div>
            </div>
            {/* Threshold percentage bulk action */}
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <label className="text-sm text-muted-foreground">For cards under</label>
              <Input
                type="number"
                step="0.01"
                min="0"
                value={thresholdPrice}
                onChange={(e) => setThresholdPrice(e.target.value)}
                placeholder="price"
                className="h-7 w-20 text-xs"
              />
              <span className="text-sm text-muted-foreground">{currency}, use</span>
              <PercentSelect
                value={thresholdPct}
                onChange={setThresholdPct}
                className="text-xs"
              />
              <Button
                size="sm"
                variant="outline"
                onClick={handleApplyThreshold}
                disabled={buyItems.length === 0}
                className="h-7 text-xs"
              >
                Apply
              </Button>
            </div>
            <div className="text-sm">
              <div className="font-semibold mb-1">Total Deal Value:</div>
              <div className="flex flex-wrap gap-x-4 gap-y-1 text-muted-foreground">
                <span>TCG: {formatPrice(buyTotals.tcgMarket)}</span>
                <span>CM Avg: {formatPrice(buyTotals.cmAvg)}</span>
                <span>CM Low: {formatPrice(buyTotals.cmLowest)}</span>
                <span className="font-semibold text-blue-600">Final: {formatDual(buyTotals.finalValue)}</span>
              </div>
            </div>
            {selectedIds.size > 0 && (
              <div className="text-sm border-t pt-2">
                <div className="font-semibold mb-1">Selected ({selectedIds.size}) Value:</div>
                <div className="flex flex-wrap gap-x-4 gap-y-1 text-muted-foreground">
                  <span>TCG: {formatPrice(selectedTotals.tcgMarket)}</span>
                  <span>CM Avg: {formatPrice(selectedTotals.cmAvg)}</span>
                  <span>CM Low: {formatPrice(selectedTotals.cmLowest)}</span>
                  <span className="font-semibold text-blue-600">Final: {formatDual(selectedTotals.finalValue)}</span>
                </div>
              </div>
            )}
          </div>
        </CardContent>
      </Card>

      {buyItems.length > 0 && (
        <Card className="rounded-2xl p-4 shadow mb-4">
          <CardContent className="p-0">
            {/* Currency Selector - only show if secondary currency is enabled */}
            {secondaryCurrency && selectedIds.size > 0 && (
              <div className="mb-3 p-3 bg-blue-50 rounded-lg border border-blue-200">
                <label className="block text-sm font-semibold mb-2">
                  Enter deal amount in:
                </label>
                <div className="flex gap-3">
                  <label className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="radio"
                      name="buyCurrency"
                      checked={buyCurrency === currency}
                      onChange={() => { setBuyCurrency(currency); setNegotiatedTotal(""); }}
                      className="w-4 h-4"
                    />
                    <span className="text-sm font-medium">{currency} (Primary)</span>
                  </label>
                  <label className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="radio"
                      name="buyCurrency"
                      checked={buyCurrency === secondaryCurrency}
                      onChange={() => { setBuyCurrency(secondaryCurrency); setNegotiatedTotal(""); }}
                      className="w-4 h-4"
                    />
                    <span className="text-sm font-medium">{secondaryCurrency} (Secondary)</span>
                  </label>
                </div>
                <p className="text-xs text-blue-600 mt-2">
                  Deal amount will be converted to {currency} for storage
                </p>
              </div>
            )}
            
            {selectedIds.size > 0 && (
              <label className="mb-3 block text-sm font-medium">Negotiated incoming lot total ({buyCurrency})
                <Input type="number" step={buyCurrency === "ISK" ? "1" : "0.01"} min="0" value={negotiatedTotal}
                  onChange={event => setNegotiatedTotal(event.target.value)} placeholder="Use calculated offer" className="mt-1 max-w-xs" />
              </label>
            )}
            {selectedIds.size > 0 && (
              <TransactionDetailsFields
                value={transactionDetails}
                onChange={setTransactionDetails}
                type="buy"
              />
            )}

            <div className="flex flex-wrap gap-3">
              <Button
                size="sm"
                variant="outline"
                onClick={toggleSelectAll}
              >
                {selectedIds.size === buyItems.length ? (
                  <>
                    <CheckSquare className="h-4 w-4 mr-2" />
                    Deselect All
                  </>
                ) : (
                  <>
                    <Square className="h-4 w-4 mr-2" />
                    Select All
                  </>
                )}
              </Button>
              <Button
                size="sm"
                variant="default"
                onClick={() => openReview("buy")}
                disabled={selectedIds.size === 0 || isCompletingDeal}
                className="bg-blue-600 hover:bg-blue-700"
              >
                Finish as Buy ({selectedIds.size})
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => setShowInventoryModal(true)}
                disabled={selectedIds.size === 0 || isCompletingDeal}
                className="border-green-300 text-green-700 hover:bg-green-50"
              >
                <Calculator className="h-4 w-4 mr-2" />
                Finish as Trade ({selectedIds.size})
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={handleSaveAsPending}
                disabled={selectedIds.size === 0 || savingPending}
              >
                <Save className="h-4 w-4 mr-2" />
                Save as Pending ({selectedIds.size})
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={handleOpenShareModal}
                disabled={selectedIds.size === 0}
                className="border-blue-300 text-blue-700 hover:bg-blue-50"
              >
                <Share2 className="h-4 w-4 mr-2" />
                Share Offer ({selectedIds.size})
              </Button>
              {hasMultipleTiers && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={handleOpenSplitModal}
                  className="border-purple-300 text-purple-700 hover:bg-purple-50"
                >
                  <Scissors className="h-4 w-4 mr-2" />
                  Split Offer
                </Button>
              )}
              <Button
                size="sm"
                variant="secondary"
                onClick={clearBuyList}
              >
                Clear All
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      <div className="grid gap-3">
        {buyItems.length === 0 && (
          <Card>
            <CardContent className="p-6 text-center text-muted-foreground">
              No deal items yet. Add cards from Card Search (Vendor Toolkit → Search).
            </CardContent>
          </Card>
        )}
        {groupedBuyItems.map((group) => (
          <div key={group.pct}>
            {hasMultipleTiers && (
              <div className="flex items-center gap-2 mb-2 mt-3 px-1">
                <div className="h-px flex-1 bg-blue-200" />
                <span className="text-xs font-semibold text-blue-700 bg-blue-50 px-3 py-1 rounded-full">
                  {group.pct}% tier — {group.items.length} card{group.items.length !== 1 ? 's' : ''} — Total: {formatDual(group.total)}
                </span>
                <div className="h-px flex-1 bg-blue-200" />
              </div>
            )}
            {group.items.map((it) => {
              const values = calculateItemValue(it);
              const isSelected = selectedIds.has(it.entryId);
              
              return (
                <Card key={it.entryId} className={`rounded-2xl p-3 mb-3 ${isSelected ? 'ring-2 ring-blue-600' : ''}`}>
                  <div className="flex items-start gap-3">
                    <div
                      className="flex-shrink-0 cursor-pointer mt-1"
                      onClick={() => toggleSelection(it.entryId)}
                    >
                      {isSelected ? (
                        <CheckSquare className="h-5 w-5 text-blue-600" />
                      ) : (
                        <Square className="h-5 w-5 text-muted-foreground" />
                      )}
                    </div>
                    {it.image && (
                      <img
                        src={it.image}
                        alt={it.name}
                        className="h-20 w-16 rounded-lg object-cover flex-shrink-0"
                      />
                    )}
                    <div className="min-w-0 flex-1">
                      <div className="truncate font-medium">{it.name}</div>
                      <div className="truncate text-xs text-muted-foreground">
                        {it.set} • {it.rarity} • #{it.number}
                      </div>
                      {it.isGraded ? (
                        <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
                          <div className="col-span-2">
                            <GradingBadge company={it.gradingCompany} grade={it.grade} />
                          </div>
                          <div className="font-semibold col-span-2">
                            Graded Value ({it.buyPct ?? buyDefaultPct}%): {formatDual(values.isGraded ? values.graded : values.suggested)}
                          </div>
                        </div>
                      ) : (
                        <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
                          <div>TCG ({it.buyPct ?? buyDefaultPct}%): {formatPrice(values.tcg)}</div>
                          <div>CM Avg ({it.buyPct ?? buyDefaultPct}%): {formatPrice(values.cmAvg)}</div>
                          <div>CM Low ({it.buyPct ?? buyDefaultPct}%): {formatPrice(values.cmLowest)}</div>
                          <div className="font-semibold">Suggested: {formatDual(values.suggested)}</div>
                        </div>
                      )}
                      <div className="mt-2 flex items-center gap-2">
                        <label className="text-xs font-semibold">Final Unit:</label>
                        <Input
                          type="number"
                          step="0.01"
                          value={it.overrideValue ?? (values.isGraded ? values.graded.toFixed(2) : values.suggested.toFixed(2))}
                          onChange={(e) => updateOverrideValue(it.entryId, e.target.value)}
                          className="h-7 w-24 text-xs"
                        />
                        {it.overrideValue && (
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => updateOverrideValue(it.entryId, "")}
                            className="h-7 text-xs"
                          >
                            Reset
                          </Button>
                        )}
                        {values.qty > 1 && (
                          <span className="text-xs text-muted-foreground">
                            × {values.qty} = {formatDual(values.finalTotal)}
                          </span>
                        )}
                      </div>
                    </div>
                    <div className="flex flex-col gap-2">
                      {!it.isGraded && (
                        <ConditionSelect
                          value={it.condition}
                          onChange={(v) => updateBuyCondition(it.entryId, v)}
                        />
                      )}
                      <Input
                        type="number"
                        min="1"
                        value={it.quantity || 1}
                        onChange={(e) => updateBuyQuantity(it.entryId, e.target.value)}
                        className="h-8 w-16 text-xs"
                        placeholder="Qty"
                      />
                      <PercentSelect
                        value={it.buyPct ?? buyDefaultPct}
                        onChange={(val) => updateBuyPct(it.entryId, val)}
                        className="text-xs"
                      />
                      <Button
                        size="sm"
                        variant="destructive"
                        onClick={() => removeFromBuy(it.entryId)}
                      >
                        <Trash className="h-4 w-4" />
                      </Button>
                    </div>
                  </div>
                </Card>
              );
            })}
          </div>
        ))}
      </div>

      {/* Card Photo Scanner Modal */}
      {showCardScanner && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4">
          <Card className="max-w-2xl w-full max-h-[90vh] overflow-auto">
            <CardContent className="p-6">
              <CardPhotoScanner
                allowQuantity
                onManualEntry={() => { setShowCardScanner(false); setShowManualEntry(true); }}
                onAddCards={handleScannedCardsAdd}
                onClose={() => setShowCardScanner(false)}
              />
            </CardContent>
          </Card>
        </div>
      )}

      {/* Manual Card Entry Modal */}
      {showManualEntry && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4">
          <Card className="max-w-2xl w-full max-h-[90vh] overflow-auto">
            <CardContent className="p-6">
              <ManualCardEntry
                onAddCard={handleManualCardAdd}
                onCancel={() => setShowManualEntry(false)}
                mode="vendor"
              />
            </CardContent>
          </Card>
        </div>
      )}

      {/* Pending Deals Modal */}
      {showPendingModal && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4">
          <Card className="max-w-2xl w-full max-h-[80vh] overflow-auto">
            <CardContent className="p-6">
              <div className="flex items-center justify-between mb-4">
                <h2 className="text-xl font-bold">Pending Deals</h2>
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={() => setShowPendingModal(false)}
                >
                  ×
                </Button>
              </div>
              
              {pendingDeals.length === 0 ? (
                <p className="text-center text-muted-foreground py-8">No pending deals</p>
              ) : (
                <div className="space-y-3">
                  {pendingDeals.map(deal => (
                    <Card key={deal.id} className="p-3">
                      <div className="flex items-center justify-between">
                        <div className="flex-1">
                          <div className="font-semibold">{deal.description || `${deal.items.length} cards`}</div>
                          <div className="text-sm text-muted-foreground">
                            {deal.items.length} card{deal.items.length !== 1 ? 's' : ''} • {new Date(deal.date).toLocaleString()}
                          </div>
                          <div className="text-sm font-semibold text-blue-600">
                            {deal.totalValue == null ? "Review remaining cards" : `Value: ${formatPrice(deal.totalValue)}`}
                          </div>
                        </div>
                        <div className="flex gap-2">
                          <Button
                            size="sm"
                            onClick={() => handleLoadPending(deal)}
                          >
                            Load
                          </Button>
                          <Button
                            size="sm"
                            variant="destructive"
                            onClick={() => handleDeletePending(deal.id)}
                            disabled={savingPending}
                          >
                            <Trash className="h-4 w-4" />
                          </Button>
                        </div>
                      </div>
                    </Card>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>
        </div>
      )}

      {/* Inventory Selection Modal */}
      {showInventoryModal && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4">
          <Card className="max-w-4xl w-full max-h-[80vh] overflow-auto">
            <CardContent className="p-6">
              <div className="flex items-center justify-between mb-4">
                <div>
                  <h2 className="text-xl font-bold">Select Cards to Trade Out</h2>
                  <p className="text-sm text-muted-foreground mt-1">
                    Choose cards from your inventory to give away in this trade
                  </p>
                </div>
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={handleCancelInventorySelection}
                >
                  ×
                </Button>
              </div>

              <div className="mb-4">
                <Input
                  type="text"
                  placeholder="Search inventory (card name, set, number, condition, grade...)"
                  value={inventorySearchQuery}
                  onChange={(e) => setInventorySearchQuery(e.target.value)}
                  className="w-full"
                />
              </div>

              <div className="mb-4 flex items-center justify-between">
                <Button
                  size="sm"
                  variant="outline"
                  onClick={handleSelectAllInventory}
                >
                  {filteredInventoryItems.length > 0 && filteredInventoryItems.every(it => selectedInventoryIds.has(it.entryId)) ? "Deselect All" : "Select All"}
                </Button>
                <div className="text-sm text-muted-foreground">
                  {selectedInventoryIds.size} card{selectedInventoryIds.size !== 1 ? 's' : ''} selected
                  {inventorySearchQuery && ` • ${filteredInventoryItems.length} match${filteredInventoryItems.length !== 1 ? 'es' : ''}`}
                </div>
              </div>

              {collectionItems.length === 0 ? (
                <p className="text-center text-muted-foreground py-8">No cards in inventory</p>
              ) : filteredInventoryItems.length === 0 ? (
                <p className="text-center text-muted-foreground py-8">No cards match your search</p>
              ) : (
                <div className="space-y-2 max-h-[50vh] overflow-y-auto">
                  {filteredInventoryItems.map(item => {
                    const isSelected = selectedInventoryIds.has(item.entryId);
                    const metrics = computeItemMetrics(item, currency);
                    const vendorPrice = metrics.suggested;

                    return (
                      <div
                        key={item.entryId}
                        onClick={() => toggleInventorySelection(item.entryId)}
                        className={`flex items-center gap-3 p-3 rounded-lg border cursor-pointer transition-all ${
                          isSelected ? 'border-blue-500 bg-blue-50' : 'border-border hover:bg-muted'
                        }`}
                      >
                        <div className="flex-shrink-0">
                          {isSelected ? (
                            <CheckSquare className="h-5 w-5 text-blue-600" />
                          ) : (
                            <Square className="h-5 w-5 text-muted-foreground" />
                          )}
                        </div>
                        {item.image && (
                          <img
                            src={item.image}
                            alt={item.name}
                            className="h-16 w-12 rounded object-cover flex-shrink-0"
                          />
                        )}
                        <div className="flex-1 min-w-0">
                          <div className="font-medium truncate">{item.name}</div>
                          <div className="text-sm text-muted-foreground truncate">
                            {item.set} • #{item.number} • {item.condition}
                          </div>
                          <div className="text-sm font-semibold text-green-600 mt-1">
                            Vendor Price: {formatPrice(vendorPrice)}
                          </div>
                          {isSelected && <div className="mt-2 flex flex-wrap gap-3 text-sm" onClick={event => event.stopPropagation()}>
                            <label>Copies to give
                              <Input type="number" min="1" max={item.quantity ?? 1} value={outgoingTerms[item.entryId]?.quantity ?? 1}
                                onChange={event => { const quantity = event.target.value; setOutgoingTerms(prev => ({ ...prev, [item.entryId]: { ...prev[item.entryId], quantity } })); }} />
                            </label>
                            <label>Agreed unit value ({currency})
                              <Input type="number" min="0" step={currency === "ISK" ? "1" : "0.01"} placeholder={String(vendorPrice)}
                                value={outgoingTerms[item.entryId]?.amount ?? ""}
                                onChange={event => { const amount = event.target.value; setOutgoingTerms(prev => ({ ...prev, [item.entryId]: { ...prev[item.entryId], amount } })); }} />
                            </label>
                          </div>}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}

              {secondaryCurrency && (
                <div className="mt-4 p-3 bg-blue-50 rounded-lg border border-blue-200">
                  <label className="block text-sm font-semibold mb-2">
                    Enter deal value in:
                  </label>
                  <div className="flex gap-3">
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="radio"
                        name="buyTradeCurrency"
                        checked={buyCurrency === currency}
                        onChange={() => { setBuyCurrency(currency); setNegotiatedTotal(""); }}
                        className="w-4 h-4"
                      />
                      <span className="text-sm font-medium">{currency} (Primary)</span>
                    </label>
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="radio"
                        name="buyTradeCurrency"
                        checked={buyCurrency === secondaryCurrency}
                        onChange={() => { setBuyCurrency(secondaryCurrency); setNegotiatedTotal(""); }}
                        className="w-4 h-4"
                      />
                      <span className="text-sm font-medium">{secondaryCurrency} (Secondary)</span>
                    </label>
                  </div>
                  <p className="text-xs text-blue-600 mt-2">
                    Deal values will be converted to {currency} for storage.
                  </p>
                </div>
              )}

              <div className="mt-4 p-3 bg-purple-50 rounded-lg border border-purple-200">
                <label className="block text-sm font-semibold mb-2">
                  Include Cash in Trade (Optional)
                </label>
                <div className="flex flex-wrap gap-3 items-center mb-3">
                  <div className="flex gap-3">
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="radio"
                        name="buyTradeCashDirection"
                        checked={cashDirection === "in"}
                        onChange={() => setCashDirection("in")}
                        className="w-4 h-4"
                      />
                      <span className="text-sm font-medium">Receiving Cash</span>
                    </label>
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="radio"
                        name="buyTradeCashDirection"
                        checked={cashDirection === "out"}
                        onChange={() => setCashDirection("out")}
                        className="w-4 h-4"
                      />
                      <span className="text-sm font-medium">Paying Cash</span>
                    </label>
                  </div>
                  {secondaryCurrency && (
                    <div className="flex gap-3">
                      <label className="flex items-center gap-2 cursor-pointer">
                        <input
                          type="radio"
                          name="dealCashCurrency"
                          checked={cashCurrency === currency}
                          onChange={() => setCashCurrency(currency)}
                          className="w-4 h-4"
                        />
                        <span className="text-sm font-medium">{currency}</span>
                      </label>
                      <label className="flex items-center gap-2 cursor-pointer">
                        <input
                          type="radio"
                          name="dealCashCurrency"
                          checked={cashCurrency === secondaryCurrency}
                          onChange={() => setCashCurrency(secondaryCurrency)}
                          className="w-4 h-4"
                        />
                        <span className="text-sm font-medium">{secondaryCurrency}</span>
                      </label>
                    </div>
                  )}
                </div>
                <Input
                  type="number"
                  step="0.01"
                  min="0"
                  placeholder={`Cash amount (${cashCurrency})`}
                  value={cashAmount}
                  onChange={(e) => setCashAmount(e.target.value)}
                  className="w-full"
                />
                <p className="text-xs text-purple-600 mt-2">
                  Cash is saved as entered in {cashCurrency}, with the converted {currency} amount and FX rate on the transaction.
                </p>
              </div>

              <div className="mt-6 flex flex-wrap gap-3 justify-end">
                <Button variant="outline" disabled={savingPending || isCompletingDeal} onClick={handleSaveAsPending}>Save trade draft</Button>
                <Button
                  variant="outline"
                  onClick={handleCancelInventorySelection}
                  disabled={isCompletingDeal}
                >
                  Cancel
                </Button>
                <Button
                  onClick={() => openReview("trade")}
                  disabled={selectedInventoryIds.size === 0 || isCompletingDeal}
                  className="bg-green-600 hover:bg-green-700"
                >
                  Review trade
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>
      )}

      {/* Share Buy Offer Modal */}
      {showShareModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center">
          <div 
            className="absolute inset-0 bg-black/50"
            onClick={() => setShowShareModal(false)}
          />
          <Card className="relative z-10 w-full max-w-2xl mx-4 max-h-[90vh] overflow-y-auto rounded-2xl">
            <CardContent className="p-6">
              <div className="flex items-center justify-between mb-4">
                <div className="flex items-center gap-2">
                  <Share2 className="h-6 w-6 text-blue-600" />
                  <h2 className="text-xl font-bold">Share Cash Offer</h2>
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setShowShareModal(false)}
                >
                  <X className="h-5 w-5" />
                </Button>
              </div>

              {/* Preview of cards being shared */}
              <div className="mb-6">
                <h3 className="font-semibold mb-3">Cards in this offer ({selectedIds.size})</h3>
                <div className="space-y-2 max-h-60 overflow-y-auto border rounded-lg p-3 bg-gray-50">
                  {buyItems.filter(it => selectedIds.has(it.entryId)).map(item => {
                    const values = calculateItemValue(item);
                    const qty = item.quantity || 1;
                    return (
                      <div key={item.entryId} className="flex items-center gap-3 p-2 bg-white rounded-lg">
                        {item.image && (
                          <img
                            src={item.image}
                            alt={item.name}
                            className="h-12 w-9 rounded object-cover"
                          />
                        )}
                        <div className="flex-1 min-w-0">
                          <div className="font-medium text-sm truncate">
                            {item.name}{qty > 1 && ` (x${qty})`}
                          </div>
                          <div className="text-xs text-muted-foreground truncate">
                            {item.set} #{item.number}
                            {item.isGraded && ` • ${item.gradingCompany} ${item.grade}`}
                          </div>
                        </div>
                        <div className="text-sm font-semibold text-blue-600">
                          {formatDual(sharedValues?.lines[item.entryId] ?? values.finalTotal)}
                        </div>
                      </div>
                    );
                  })}
                </div>
                <div className="mt-3 p-3 bg-blue-50 border border-blue-200 rounded-lg">
                  <div className="text-lg font-bold text-blue-700">
                    Total Cash Offer: {formatDual(sharedValues?.total ?? selectedTotals.finalValue)}
                  </div>
                </div>
              </div>

              {/* Share Options */}
              <div className="space-y-4">
                {/* Copy Text Summary */}
                <div className="p-4 border rounded-lg">
                  <h4 className="font-semibold mb-2 flex items-center gap-2">
                    <Copy className="h-4 w-4" />
                    Copy Text Summary
                  </h4>
                  <p className="text-sm text-muted-foreground mb-3">
                    Copy a formatted text summary to paste in messages, social media, or anywhere else.
                  </p>
                  <Button
                    onClick={handleCopyTextSummary}
                    variant="outline"
                    className="w-full"
                  >
                    {copiedText ? (
                      <>
                        <Check className="h-4 w-4 mr-2 text-green-600" />
                        Copied!
                      </>
                    ) : (
                      <>
                        <Copy className="h-4 w-4 mr-2" />
                        Copy to Clipboard
                      </>
                    )}
                  </Button>
                </div>

                {/* Generate Share Link */}
                <div className="p-4 border rounded-lg">
                  <h4 className="font-semibold mb-2 flex items-center gap-2">
                    <Link className="h-4 w-4" />
                    Generate Share Link
                  </h4>
                  <p className="text-sm text-muted-foreground mb-3">
                    Create a link that shows your cash offer with card images. Link expires in 24 hours.
                  </p>
                  
                  {!shareLink ? (
                    <Button
                      onClick={handleGenerateShareLink}
                      disabled={shareLoading}
                      className="w-full bg-blue-600 hover:bg-blue-700"
                    >
                      {shareLoading ? (
                        <>
                          <div className="animate-spin rounded-full h-4 w-4 border-b-2 border-white mr-2" />
                          Generating...
                        </>
                      ) : (
                        <>
                          <Link className="h-4 w-4 mr-2" />
                          Generate Link
                        </>
                      )}
                    </Button>
                  ) : (
                    <div className="space-y-2">
                      <div className="flex gap-2">
                        <Input
                          value={shareLink}
                          readOnly
                          className="bg-gray-50 text-sm"
                        />
                        <Button
                          onClick={handleCopyShareLink}
                          variant="outline"
                          className="flex-shrink-0"
                        >
                          {copiedLink ? (
                            <Check className="h-4 w-4 text-green-600" />
                          ) : (
                            <Copy className="h-4 w-4" />
                          )}
                        </Button>
                      </div>
                      {copiedLink && (
                        <p className="text-sm text-green-600">Link copied to clipboard!</p>
                      )}
                    </div>
                  )}
                </div>
              </div>

              <div className="mt-6 flex justify-end">
                <Button
                  variant="outline"
                  onClick={() => setShowShareModal(false)}
                >
                  Close
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>
      )}

      {/* Split Offer Modal */}
      {showSplitModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center">
          <div className="absolute inset-0 bg-black/50" onClick={() => setShowSplitModal(false)} />
          <Card className="relative z-10 w-full max-w-2xl mx-4 max-h-[90vh] overflow-y-auto rounded-2xl">
            <CardContent className="p-6">
              <div className="flex items-center justify-between mb-4">
                <div className="flex items-center gap-2">
                  <Scissors className="h-6 w-6 text-purple-600" />
                  <h2 className="text-xl font-bold">Split Offer by Tier</h2>
                </div>
                <Button variant="ghost" size="sm" onClick={() => setShowSplitModal(false)}>
                  <X className="h-5 w-5" />
                </Button>
              </div>

              <div className="space-y-4">
                {groupedBuyItems.map(({ pct, items, total }) => (
                  <Card key={pct} className="p-4 border-2 border-purple-100">
                    <div className="flex items-center justify-between mb-3">
                      <div>
                        <span className="text-lg font-bold text-purple-700">{pct}% Tier</span>
                        <span className="ml-2 text-sm text-muted-foreground">
                          {items.length} card{items.length !== 1 ? 's' : ''}
                        </span>
                      </div>
                      <div className="text-lg font-bold text-blue-600">
                        {formatDual(total)}
                      </div>
                    </div>

                    {/* Card preview */}
                    <div className="space-y-1 max-h-32 overflow-y-auto mb-3 border rounded-lg p-2 bg-gray-50">
                      {items.map(item => {
                        const values = calculateItemValue(item);
                        const qty = item.quantity || 1;
                        return (
                          <div key={item.entryId} className="flex items-center gap-2 text-xs">
                            {item.image && (
                              <img src={item.image} alt={item.name} className="h-8 w-6 rounded object-cover" />
                            )}
                            <span className="flex-1 truncate">{item.name}{qty > 1 && ` (x${qty})`}</span>
                            <span className="font-semibold">{formatPrice(values.finalTotal ?? values.finalValue ?? 0)}</span>
                          </div>
                        );
                      })}
                    </div>

                    {/* Actions */}
                    <div className="flex flex-wrap gap-2">
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => handleCopySplitText(pct, items)}
                      >
                        {splitCopied[pct] === 'text' ? (
                          <><Check className="h-3 w-3 mr-1 text-green-600" /> Copied!</>
                        ) : (
                          <><Copy className="h-3 w-3 mr-1" /> Copy Text</>
                        )}
                      </Button>

                      {!splitShareLinks[pct] ? (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => handleGenerateSplitShareLink(pct, items, total)}
                          disabled={splitShareLoading[pct]}
                          className="border-blue-300 text-blue-700"
                        >
                          {splitShareLoading[pct] ? (
                            <><div className="animate-spin rounded-full h-3 w-3 border-b-2 border-blue-600 mr-1" /> Generating...</>
                          ) : (
                            <><Link className="h-3 w-3 mr-1" /> Share Link</>
                          )}
                        </Button>
                      ) : (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => handleCopySplitLink(pct)}
                          className="border-green-300 text-green-700"
                        >
                          {splitCopied[pct] === 'link' ? (
                            <><Check className="h-3 w-3 mr-1 text-green-600" /> Copied!</>
                          ) : (
                            <><Link className="h-3 w-3 mr-1" /> Copy Link</>
                          )}
                        </Button>
                      )}

                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => handleSaveSplitTierAsPending(items, pct, total)}
                        disabled={pendingDeals.length >= 5 || savingPending}
                        className="border-orange-300 text-orange-700"
                      >
                        <Save className="h-3 w-3 mr-1" /> Save to Pending
                      </Button>
                    </div>
                  </Card>
                ))}
              </div>

              <div className="mt-6 flex justify-end">
                <Button variant="outline" onClick={() => setShowSplitModal(false)}>Close</Button>
              </div>
            </CardContent>
          </Card>
        </div>
      )}

      {/* Condition Pricing Note */}
      {buyItems.some(it => it.condition !== "NM") && (
        <Card className="mt-4 border-yellow-200 bg-yellow-50">
          <CardContent className="p-3">
            <p className="text-sm text-yellow-800">
              <strong>Note:</strong> Prices for non-NM condition cards are estimated based on TCGPlayer condition pricing ratios, as CardMarket API only provides actual data for Near Mint (NM) cards.
            </p>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

export const DealCalculator = BuyCalculator;
