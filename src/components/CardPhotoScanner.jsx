import { getGradeOptions, getGradeLabel, gradeForCompany, normalizeGrading } from "@/utils/grading";
import { useState, useCallback, useRef, useEffect } from "react";
import { LiveCardCamera } from "@/components/LiveCardCamera";
import { rankScannedPrintings, reviewedScanLine, scanReady, scanLanguage, scanCatalogScope, SCAN_LANGUAGES } from "@/utils/dealPhotoReview";
import { SUPPORTED_CURRENCIES, getCardmarketAvg, computeTcgPrice } from "@/utils/cardHelpers";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Camera, Upload, X, Check, AlertTriangle, Loader2, Search, RotateCcw, Trash2 } from "lucide-react";
import { motion, AnimatePresence } from "framer-motion";
import { getFunctions, httpsCallable } from "firebase/functions";
import { useApp } from "@/contexts/AppContext";
import { apiSearchCardsHybrid, apiFetchMarketPrices, enrichCardWithMarketPrices } from "@/utils/apiHelpers";
import { ConditionSelect } from "@/components/CardComponents";

const GRADING_COMPANIES = [
  { value: "PSA", label: "PSA" },
  { value: "CGC", label: "CGC" },
  { value: "BGS", label: "BGS (Beckett)" },
  { value: "SGC", label: "SGC" },
  { value: "ACE", label: "ACE" },
  { value: "Other", label: "Other" },
];


function confidenceColor(c) {
  if (c >= 0.85) return "text-green-600 bg-green-50 border-green-200";
  if (c >= 0.5) return "text-yellow-600 bg-yellow-50 border-yellow-200";
  return "text-red-600 bg-red-50 border-red-200";
}

function confidenceLabel(c) {
  if (c >= 0.85) return "Printing matched";
  if (c >= 0.5) return "Check printing";
  return "Manual review";
}

/**
 * CardPhotoScanner — shared component for Trade and Buy calculators.
 * Three phases: Capture -> Processing -> Review.
 * Supports continuous scanning (Scan More) without overwriting previous results.
 */
export function CardPhotoScanner({ onAddCards, onClose, allowQuantity = false, onManualEntry }) {
  const { user, currency = "EUR" } = useApp();

  const [phase, setPhase] = useState("capture");
  const [imageFile, setImageFile] = useState(null);
  const [imagePreview, setImagePreview] = useState(null);
  const [liveCamera, setLiveCamera] = useState(false);
  const request = useRef(null);
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    if (!imageFile) { setImagePreview(null); return; }
    const preview = URL.createObjectURL(imageFile);
    setImagePreview(preview);
    return () => URL.revokeObjectURL(preview);
  }, [imageFile]);
  const [isDragging, setIsDragging] = useState(false);

  const [statusText, setStatusText] = useState("");
  const [matchProgress, setMatchProgress] = useState({ done: 0, total: 0 });

  const [reviewCards, setReviewCards] = useState([]);
  const [error, setError] = useState(null);

  const fileInputRef = useRef(null);
  const cameraInputRef = useRef(null);

  // ── Phase 1: Capture ──────────────────────────────────────────────

  const handleFileSelect = useCallback((file) => {
    if (!file || !file.type.startsWith("image/")) return;
    setImageFile(file);
    setLiveCamera(false);
    setError(null);
  }, []);

  const handleDrop = useCallback((e) => {
    e.preventDefault();
    setIsDragging(false);
    const file = e.dataTransfer?.files?.[0];
    handleFileSelect(file);
  }, [handleFileSelect]);

  const resetCapture = useCallback(() => {
    setImageFile(null);
    setLiveCamera(false);
    setError(null);
    setPhase("capture");
  }, []);

  // ── Phase 2: Processing ───────────────────────────────────────────

  const handleScan = useCallback(async (file) => {
    if (!file || request.current) return;
    if (!user) { setError("Sign in to identify a card, or enter its details manually."); return; }
    const controller = new AbortController();
    request.current = controller;
    setMatchProgress({ done: 0, total: 0 });
    setPhase("processing");
    setError(null);
    setStatusText("Analyzing photo...");

    try {
      // Convert image to base64 and send directly (skip Storage round-trip)
      const base64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(",")[1]);
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });

      if (controller.signal.aborted) return;
      const functions = getFunctions();
      const parseCardPhotoFn = httpsCallable(functions, "parseCardPhoto");
      const result = await parseCardPhotoFn({
        imageBase64: base64,
        mimeType: file.type || "image/jpeg",
      });
      if (controller.signal.aborted) return;
      const { cards } = result.data;

      if (!cards || cards.length === 0) {
        setError("No cards detected in the photo. Try a clearer image with cards face-up.");
        setPhase("capture");
        return;
      }

      setStatusText(`Matching ${cards.length} card${cards.length !== 1 ? "s" : ""}...`);
      setMatchProgress({ done: 0, total: cards.length });

      let completed = 0;
      const searchPromises = cards.map(async (detected, i) => {
        const nameQuery = (detected.name || "").trim();
        const language = scanLanguage(detected.language);
        const languageScope = scanCatalogScope(language);
        const query = [nameQuery, detected.collectorNumber].filter(Boolean).join(" ");
        let results = [];
        if (nameQuery && languageScope) {
          try {
            results = await apiSearchCardsHybrid(query, { maxResults: 20, languageScope, signal: controller.signal });
            if (!results.length && query !== nameQuery && !controller.signal.aborted) {
              results = await apiSearchCardsHybrid(nameQuery, { maxResults: 20, languageScope, signal: controller.signal });
            }
          } catch { /* The detected fields can still be corrected by hand. */ }
        }
        const ranked = rankScannedPrintings(detected, results);
        const best = ranked[0];
        const exact = best?.exact && ranked.filter((candidate) => candidate.exact).length === 1 && detected.confidence >= 0.85;
        let enrichedMatch = best?.card || null;
        // The name-based pricing endpoint is English. Use the Japanese catalog's
        // own embedded evidence for a Japanese printing.
        if (enrichedMatch && languageScope === "english" && !controller.signal.aborted &&
            !getCardmarketAvg(enrichedMatch) && !computeTcgPrice(enrichedMatch)) {
          try {
            const prices = await apiFetchMarketPrices(enrichedMatch);
            if (prices) enrichedMatch = enrichCardWithMarketPrices({
              ...enrichedMatch, prices: { ...enrichedMatch.prices },
            }, prices);
          } catch { /* The printing can be confirmed without a market quote. */ }
        }
        if (controller.signal.aborted) return null;
        completed++;
        setMatchProgress({ done: completed, total: cards.length });
        setStatusText(`Matching cards... (${completed}/${cards.length})`);
        const grading = normalizeGrading(detected.gradingCompany || "PSA", detected.grade);
        return {
          _scanId: `scan-${Date.now()}-${i}`,
          detected,
          match: enrichedMatch,
          confidence: exact ? detected.confidence : best ? 0.6 : 0.3,
          confirmed: !!exact,
          quantity: 1, language,
          rejected: false,
          condition: "NM",
          isGraded: detected.isGraded || false,
          gradingCompany: grading?.gradingCompany || detected.gradingCompany || "PSA",
          grade: grading?.grade || "",
          manualPrice: "",
          manualPriceCurrency: currency,
          searchResults: ranked.map((entry) => entry.card).slice(0, 8),
          showAlternatives: false,
        };
      });

      const matched = await Promise.all(searchPromises);
      if (controller.signal.aborted) return;
      setReviewCards(matched);
      setPhase("review");
    } catch (err) {
      if (controller.signal.aborted) return;
      setError(err.message || "Failed to scan cards. Please try again.");
      setPhase("capture");
    }
    finally { if (request.current === controller) request.current = null; }
  }, [user, currency]);

  // ── Phase 3: Review ───────────────────────────────────────────────

  const updateCard = useCallback((scanId, updates) => {
    setReviewCards((prev) =>
      prev.map((c) => (c._scanId === scanId ? { ...c, ...updates } : c))
    );
  }, []);

  const selectAlternative = useCallback((scanId, altCard) => {
    setReviewCards((prev) =>
      prev.map((c) =>
        c._scanId === scanId
          ? { ...c, match: altCard, confidence: 0.85, confirmed: true, manualPrice: "", showAlternatives: false }
          : c
      )
    );
  }, []);

  const confirmCards = useCallback(() => {
    const accepted = reviewCards
      .filter((c) => !c.rejected)
      .filter(scanReady)
      .map(reviewedScanLine);

    if (accepted.length > 0) {
      onAddCards(accepted);
    }
  }, [reviewCards, onAddCards]);

  const handleScanMore = useCallback(() => {
    confirmCards();
    resetCapture();
  }, [confirmCards, resetCapture]);

  const accepted = reviewCards.filter((c) => !c.rejected);
  const acceptedCount = accepted.reduce((sum, c) => sum + (Number(c.quantity) || 0), 0);
  const canAdd = accepted.length > 0 && accepted.every(scanReady);
  function editPrinting(card) {
    updateCard(card._scanId, {
      detected: { ...card.detected, name: card.match?.name || card.detected.name,
        setName: card.match?.set || card.detected.setName,
        collectorNumber: card.match?.number || card.detected.collectorNumber,
        variant: card.match?.variant || card.match?.finish || card.detected.variant },
      match: null, confidence: 0.3, confirmed: false, manualPrice: "",
      showAlternatives: false,
    });
  }

  // ── Render ────────────────────────────────────────────────────────

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-xl font-bold">
          {phase === "capture" && "Scan Cards"}
          {phase === "processing" && "Identifying Cards"}
          {phase === "review" && "Review Detected Cards"}
        </h2>
        <Button variant="ghost" size="icon" aria-label="Close scanner" onClick={onClose}>
          <X className="h-5 w-5" />
        </Button>
      </div>

      {error && (
        <div className="flex items-center gap-2 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
          <AlertTriangle className="h-4 w-4 flex-shrink-0" />
          {error}
        </div>
      )}

      {/* ─── Phase 1: Capture ──────────────────────────────────── */}
      {phase === "capture" && (
        <div className="space-y-4">
          <p className="text-sm text-muted-foreground">
            Take a photo or upload an image of Pokemon cards laid out on a table. Works best with 1-5 cards per photo, face-up and clearly visible.
          </p>

          {liveCamera ? (
            <LiveCardCamera onClose={() => setLiveCamera(false)} onCapture={(file) => {
              handleFileSelect(file);
              handleScan(file);
            }} />
          ) : !imagePreview ? (
            <div
              className={`relative flex flex-col items-center justify-center gap-4 rounded-xl border-2 border-dashed p-8 transition-colors ${
                isDragging
                  ? "border-primary bg-primary/5"
                  : "border-muted-foreground/25 hover:border-primary/50"
              }`}
              onDragOver={(e) => { e.preventDefault(); setIsDragging(true); }}
              onDragLeave={() => setIsDragging(false)}
              onDrop={handleDrop}
            >
              <Camera className="h-10 w-10 text-muted-foreground/50" />
              <p className="text-sm text-muted-foreground">
                Drag & drop a photo, or use the buttons below
              </p>
              <div className="flex flex-wrap justify-center gap-2">
                {navigator.mediaDevices?.getUserMedia && (
                  <Button onClick={() => setLiveCamera(true)}><Camera className="h-4 w-4 mr-2" /> Live camera</Button>
                )}
                <Button variant="outline" onClick={() => cameraInputRef.current?.click()}>
                  <Camera className="h-4 w-4 mr-2" />
                  Take Photo
                </Button>
                <Button variant="outline" onClick={() => fileInputRef.current?.click()}>
                  <Upload className="h-4 w-4 mr-2" />
                  Upload
                </Button>
              </div>
              <input
                ref={cameraInputRef}
                type="file"
                accept="image/*"
                capture="environment"
                className="hidden"
                onChange={(e) => handleFileSelect(e.target.files?.[0])}
              />
              <input
                ref={fileInputRef}
                type="file"
                accept="image/*"
                className="hidden"
                onChange={(e) => handleFileSelect(e.target.files?.[0])}
              />
            </div>
          ) : (
            <div className="space-y-3">
              <div className="relative overflow-hidden rounded-xl border">
                <img
                  src={imagePreview}
                  alt="Card photo preview"
                  className="max-h-64 w-full object-contain bg-muted/30"
                />
                <Button
                  variant="ghost"
                  size="icon"
                  className="absolute top-2 right-2 bg-black/50 text-white hover:bg-black/70"
                  onClick={resetCapture}
                >
                  <X className="h-4 w-4" />
                </Button>
              </div>
              <div className="flex gap-2">
                <Button className="flex-1" onClick={() => handleScan(imageFile)}>
                  <Search className="h-4 w-4 mr-2" />
                  Identify Cards
                </Button>
                <Button variant="outline" onClick={resetCapture}>
                  <RotateCcw className="h-4 w-4 mr-2" />
                  Retake
                </Button>
              </div>
            </div>
          )}
          {onManualEntry && <Button variant="outline" onClick={onManualEntry}>Enter card manually</Button>}
        </div>
      )}

      {/* ─── Phase 2: Processing ───────────────────────────────── */}
      {phase === "processing" && (
        <div className="flex flex-col items-center gap-4 py-8">
          <Loader2 className="h-10 w-10 animate-spin text-primary" />
          <p className="text-sm font-medium">{statusText}</p>
          {matchProgress.total > 0 && (
            <div className="w-full max-w-xs">
              <div className="h-2 rounded-full bg-muted overflow-hidden">
                <motion.div
                  className="h-full bg-primary rounded-full"
                  initial={{ width: 0 }}
                  animate={{ width: `${(matchProgress.done / matchProgress.total) * 100}%` }}
                  transition={{ duration: 0.3 }}
                />
              </div>
              <p className="mt-1 text-center text-xs text-muted-foreground">
                {matchProgress.done} / {matchProgress.total}
              </p>
            </div>
          )}
        </div>
      )}

      {/* ─── Phase 3: Review ───────────────────────────────────── */}
      {phase === "review" && (
        <div className="space-y-3">
          <p className="text-sm text-muted-foreground">
            {reviewCards.length} card{reviewCards.length !== 1 ? "s" : ""} detected.
            Review and adjust before adding.
          </p>

          <div className="max-h-[50vh] overflow-y-auto space-y-2 pr-1">
            <AnimatePresence>
              {reviewCards.map((card) => (
                <motion.div
                  key={card._scanId}
                  initial={{ opacity: 0, y: 10 }}
                  animate={{ opacity: card.rejected ? 0.4 : 1, y: 0 }}
                  exit={{ opacity: 0, height: 0 }}
                  className={`rounded-lg border p-3 ${card.rejected ? "bg-muted/50" : "bg-card"}`}
                >
                  <div className="flex gap-3">
                    {/* Thumbnail */}
                    <div className="h-20 w-14 flex-shrink-0 rounded overflow-hidden bg-muted">
                      {card.match?.image ? (
                        <img
                          src={card.match.image}
                          alt={card.match.name}
                          className="h-full w-full object-cover"
                        />
                      ) : (
                        <div className="flex h-full items-center justify-center text-xs text-muted-foreground">
                          ?
                        </div>
                      )}
                    </div>

                    {/* Details */}
                    <div className="flex-1 min-w-0 space-y-1">
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <p className="font-semibold text-sm truncate">
                            {card.match?.name || card.detected.name}
                          </p>
                          <p className="text-xs text-muted-foreground truncate">
                            {card.match?.set || card.detected.setName || "Unknown set"}
                            {(card.match?.number || card.detected.collectorNumber) &&
                              ` #${card.match?.number || card.detected.collectorNumber}`}
                          </p>
                        </div>
                        <div className="flex items-center gap-1 flex-shrink-0">
                          <span
                            className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-semibold ${confidenceColor(card.confidence)}`}
                          >
                            {confidenceLabel(card.confidence)}
                          </span>
                          <Button
                            variant="ghost"
                            size="icon"
                            className="h-7 w-7"
                            onClick={() => updateCard(card._scanId, { rejected: !card.rejected })}
                          >
                            {card.rejected ? (
                              <RotateCcw className="h-3.5 w-3.5" />
                            ) : (
                              <Trash2 className="h-3.5 w-3.5 text-red-500" />
                            )}
                          </Button>
                        </div>
                      </div>

                      {!card.rejected && (
                        <>
                          <p className="text-xs text-muted-foreground">
                            {card.language || "Language unknown"}
                            {(card.match?.variant || card.match?.finish) && ` · ${card.match.variant || card.match.finish}`}
                          </p>
                          {card.match ? (
                            <div className="space-y-1">
                              {!card.isGraded && <p className="text-xs">
                                {[
                                  [getCardmarketAvg(card.match), "Cardmarket guide", card.match.prices?.cardmarket?.currency || "EUR"],
                                  [computeTcgPrice(card.match), "TCGplayer market", card.match.prices?.tcgplayer?.currency || "USD"],
                                ].filter(([value]) => value > 0).map(([value, name, unit]) =>
                                  `${name} ${value.toFixed(2)} ${unit}`).join(" · ") || "No market reference available"}
                              </p>}
                              <button type="button" className="text-xs text-primary underline"
                                onClick={() => editPrinting(card)}>Edit printing manually</button>
                            </div>
                          ) : (
                            <div className="grid gap-1">
                              {[["name", "Card name"], ["setName", "Set"], ["collectorNumber", "Collector number"], ["variant", "Printing / finish"]].map(([key, label]) => (
                                <label key={key} className="text-xs">{label}
                                  <Input value={card.detected[key] || ""} onChange={(e) => updateCard(card._scanId, {
                                    detected: { ...card.detected, [key]: e.target.value }, confirmed: false,
                                  })} />
                                </label>
                              ))}
                              <label className="text-xs">Language
                                <select value={card.language} className="ml-1 rounded border p-1"
                                  onChange={(e) => updateCard(card._scanId, { language: e.target.value, confirmed: false, searchResults: [] })}>
                                  {[...new Set([card.language, ...SCAN_LANGUAGES])].map((lang) =>
                                    <option key={lang} value={lang}>{lang || "Unknown"}</option>)}
                                </select>
                              </label>
                            </div>
                          )}
                          {!card.confirmed && <Button variant="outline" size="sm"
                            disabled={!(card.match?.name || card.detected.name || "").trim()}
                            onClick={() => updateCard(card._scanId, { confirmed: true })}>Confirm this printing</Button>}
                          {/* Condition + Graded toggle */}
                          <div className="flex items-center gap-2 flex-wrap">
                            {!card.isGraded && (
                              <ConditionSelect
                                aria-label="Condition"
                                value={card.condition}
                                onChange={(v) => updateCard(card._scanId, { condition: v })}
                              />
                            )}
                            {allowQuantity && <label className="flex items-center gap-1 text-xs">
                              Qty <Input type="number" min="1" max="999" step="1" value={card.quantity}
                                onChange={(e) => updateCard(card._scanId, { quantity: e.target.value })}
                                className="h-8 w-16" />
                            </label>}
                            <label className="flex items-center gap-1 text-xs cursor-pointer">
                              <input
                                type="checkbox"
                                checked={card.isGraded}
                                onChange={(e) =>
                                  updateCard(card._scanId, { isGraded: e.target.checked })
                                }
                                className="rounded"
                              />
                              Graded
                            </label>
                          </div>

                          {/* Graded fields */}
                          {card.isGraded && (
                            <div className="flex items-center gap-2">
                              <select
                                value={card.gradingCompany}
                                onChange={(e) =>
                                  updateCard(card._scanId, { gradingCompany: e.target.value, grade: gradeForCompany(e.target.value, card.grade) })
                                }
                                className="rounded border px-1.5 py-0.5 text-xs"
                              >
                                {GRADING_COMPANIES.map((gc) => (
                                  <option key={gc.value} value={gc.value}>
                                    {gc.label}
                                  </option>
                                ))}
                              </select>
                              <select
                                value={card.grade}
                                onChange={(e) =>
                                  updateCard(card._scanId, { grade: e.target.value })
                                }
                                className="rounded border px-1.5 py-0.5 text-xs"
                              >
                                <option value="">Grade</option>
                                {getGradeOptions(card.gradingCompany).map((g) => (
                                  <option key={g} value={g}>
                                    {getGradeLabel(card.gradingCompany, g)}
                                  </option>
                                ))}
                              </select>
                            </div>
                          )}

                          {/* Manual price override */}
                          {(card.isGraded || card.confidence < 0.85) && (
                            <div className="flex items-center gap-1">
                              <Input
                                type="number"
                                step="0.01"
                                min="0"
                                placeholder="Manual price"
                                value={card.manualPrice}
                                onChange={(e) =>
                                  updateCard(card._scanId, { manualPrice: e.target.value })
                                }
                                className="h-7 w-24 text-xs"
                              />
                              <select
                                value={card.manualPriceCurrency}
                                onChange={(e) =>
                                  updateCard(card._scanId, { manualPriceCurrency: e.target.value })
                                }
                                className="rounded border px-1 py-0.5 text-xs h-7"
                              >
                                {[...new Set([...SUPPORTED_CURRENCIES.map(({ code }) => code), "JPY", card.manualPriceCurrency])].map((code) =>
                                  <option key={code} value={code}>{code}</option>)}
                              </select>
                            </div>
                          )}

                          {/* Show alternatives button */}
                          {card.searchResults.length > 1 && (
                            <button
                              className="text-xs text-primary hover:underline"
                              onClick={() =>
                                updateCard(card._scanId, {
                                  showAlternatives: !card.showAlternatives,
                                })
                              }
                            >
                              {card.showAlternatives ? "Hide" : "Show"} alternatives ({card.searchResults.length - 1})
                            </button>
                          )}

                          {/* Alternative matches */}
                          {card.showAlternatives && (
                            <div className="mt-1 space-y-1 rounded border bg-muted/30 p-2">
                              {card.searchResults
                                .filter((r) => r.id !== card.match?.id)
                                .map((alt) => (
                                  <button
                                    key={alt.id}
                                    className="flex w-full items-center gap-2 rounded p-1 text-left hover:bg-muted/50 transition-colors"
                                    onClick={() => selectAlternative(card._scanId, alt)}
                                  >
                                    {alt.image && (
                                      <img
                                        src={alt.image}
                                        alt={alt.name}
                                        className="h-10 w-7 rounded object-cover"
                                      />
                                    )}
                                    <div className="min-w-0">
                                      <p className="text-xs font-medium truncate">
                                        {alt.name}
                                      </p>
                                      <p className="text-[10px] text-muted-foreground truncate">
                                        {alt.set} #{alt.number}
                                      </p>
                                    </div>
                                  </button>
                                ))}
                            </div>
                          )}
                        </>
                      )}
                    </div>
                  </div>
                </motion.div>
              ))}
            </AnimatePresence>
          </div>

          {/* Action buttons */}
          <div className="flex gap-2 pt-2 border-t">
            <Button
              className="flex-1"
              onClick={() => { confirmCards(); onClose(); }}
              disabled={!canAdd}
            >
              <Check className="h-4 w-4 mr-2" />
              Add {acceptedCount} Card{acceptedCount !== 1 ? "s" : ""}
            </Button>
            <Button variant="outline" onClick={handleScanMore} disabled={!canAdd}>
              <Camera className="h-4 w-4 mr-2" />
              Add & Scan More
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
