// stage3-v6. Limited evidence fixes; same conservative missing-data policy.
function txt(v) { return v == null ? "" : String(v); }
var title = txt(normalized_title).toLowerCase();
var types = "|" + txt(type_signal).toLowerCase() + "|";
var cat = txt(category_path).toLowerCase();
var carrier = txt(media_format_raw).toLowerCase();
var narrative = txt(description_excerpt).toLowerCase() + " " + txt(aplus_excerpt).toLowerCase();
var actors = txt(actors_raw).toLowerCase();
var video = /\b(vhs|dvd|blu-ray|bluray|prime video|digital video)\b/.test(carrier);
var titleVideo = /\b(vhs|dvd|blu-ray|bluray)\b/.test(title);
var printedOrAudio = /\b(paperback|hardcover|audio cd|audio cassette|vinyl|audiobook)\b/.test(carrier);
var movieCategory = /movies & tv/.test(cat);
var riskCategory = /special interests|sports|exercise & fitness/.test(cat);
var hasPeople = txt(directors_raw) != "" || actors != "";
var hasRuntime = /\d+\s*(min|hour|hr\b|h\b)/i.test(txt(runtime_raw));
var strong = parseInt(txt(strong_content_count), 10) || 0;
var metadata = parseInt(txt(product_metadata_count), 10) || 0;
var content_class = "uncertain";
var class_reason = "insufficient_content_evidence";
var quality_state = "needs_review";
var pdi_rule_version = "stage3-v6";

// Episode/season evidence outranks a generic Set or a phrase in a plot synopsis.
var series = /\|(tvseries|tvseason|tvepisode)\|/.test(types) ||
  /\b(complete series|season\s+(\d+|one|two|three|four)|eps?\.?\s*\d+|epi\.?\s*\d+|episodes?\s*\d+)/.test(title) ||
  /\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth) season\b/.test(title) ||
  /\b(television series|tv series|sitcom)\b/.test(narrative) ||
  /\ban animated series\b/.test(narrative) ||
  (/\b(two|three|four|five|six|\d+)[- ]part serial\b/.test(narrative) && /\bseason\b/.test(narrative));
// Collection may be a brand. Require actual multi-work packaging evidence.
var years = title.match(/\b(?:19|20)\d{2}\b/g) || [];
var collection = /\b(double feature|triple feature|[2-9][- ](?:movie|film)\s+(?:set|collection)|[2-9][- ]dvd collection)\b/.test(title) ||
  (/\bbox set\b/.test(title) && /\b(films|movies|features|volumes|discs)\b/.test(title + " " + narrative)) ||
  (years.length >= 2 && /\//.test(title) && /\bset\b/.test(title)) ||
  (/\bcollection\b/.test(title) && /\b(includes|contains|featuring)\s+\w*\s*(two|three|four|five|six|\d+)\s+(films|movies|features)/.test(narrative));
var concert = video && (/music videos & concerts/.test(cat) ||
  /\b(live in concert|concert film|live concert)\b/.test(title) ||
  (/cds & vinyl/.test(cat) && /\blive\b/.test(title)) ||
  (/music videos?\s*&\s*concerts/.test(txt(genres_raw).toLowerCase()) &&
   /\b(this concert film|concert dvd|live concert|live performance|concert footage)\b/.test(narrative)));

// Positive instructional evidence, not a single generic 'learn how' in a plot.
var clearInstructionTitle = /\b(workout|yoga|pilates|aerobics?|fitness|algebra|mathematics|curriculum|instructional|lessons?|video study|skills and drills)\b/.test(title);
var specificFitness = /\b(pole dancing|softball|golf|guitar|piano|drum)\b/.test(title) &&
  (/instructors?|coaches?/.test(actors + " " + narrative) || /\b(skills|drills|technique|instruction|lessons)\b/.test(title + " " + narrative));
var educationalContext = /\b(learners|curriculum|textbook|instructors?|coaches?|instructional|skills|drills|techniques|practice|teaching|seminar|lessons)\b/g;
var instructionalHits = (narrative.match(educationalContext) || []).length;
var learnerPhrase = /\b(learners of (english|spanish)|learn (essential|basic|advanced)|learn (how to|to)\s+\w+)/.test(narrative);
var instruction = video && (clearInstructionTitle || specificFitness ||
  (instructionalHits >= 2 && (riskCategory || learnerPhrase)) ||
  (riskCategory && learnerPhrase && instructionalHits >= 1));

var carrierConflict = printedOrAudio && (titleVideo || (movieCategory && hasRuntime));
var categoryConflict = video && (/video games/.test(cat) ||
  (/books/.test(cat) && !instruction));
var narrativeFilm = /\b(feature film|motion picture|starring|directed by|the story of|a story of|drama|comedy|documentary)\b/.test(narrative);
var filmGenre = /\b(drama|comedy|thriller|horror|romance|western|science fiction|documentary|animation|mystery|action|adventure)\b/.test(txt(genres_raw).toLowerCase());

if (txt(page_status) != "valid_product" || txt(input_error) != "") {
  content_class = "not_applicable";
  class_reason = "page:" + txt(page_status) + ":" + txt(input_error);
  quality_state = txt(page_status);
} else if (normalized_title == "") {
  class_reason = "missing_title"; quality_state = "data_issue";
} else if (/\|primetypeconflict\|/.test(types)) {
  class_reason = "conflict:prime_title_type_vs_entity_type"; quality_state = "source_conflict";
} else if (carrierConflict) {
  class_reason = "conflict:carrier_vs_title_or_runtime"; quality_state = "source_conflict";
} else if (series) {
  content_class = "series"; class_reason = "explicit_episode_season_or_series_description";
} else if (collection) {
  content_class = "collection"; class_reason = "multiple_work_packaging_evidence";
} else if (instruction) {
  content_class = "non_movie";
  class_reason = "instructional_or_fitness_content:" +
    (clearInstructionTitle ? "explicit_title" : specificFitness ? "sport_or_fitness_with_instruction_context" : "corroborated_description");
} else if (categoryConflict) {
  class_reason = "conflict:video_carrier_vs_category"; quality_state = "source_conflict";
} else if (printedOrAudio || /\|(book|videogame|softwareapplication)\|/.test(types) ||
           (/books/.test(cat) && txt(isbn_raw) != "" && !video)) {
  content_class = "non_movie"; class_reason = "consistent_non_film_carrier_or_book_type";
} else if (concert) {
  content_class = "concert_or_other"; class_reason = "music_video_category_or_explicit_performance_context";
} else if (/\|(movie|primemovie)\|/.test(types) && !/\|(tvseries|tvseason|tvepisode)\|/.test(types)) {
  content_class = "movie"; class_reason = /\|primemovie\|/.test(types) ? "verified_prime_primary_movie_type" : "explicit_structured_movie_type";
} else if (riskCategory) {
  class_reason = "special_interest_content_needs_verification";
} else if (movieCategory && video && strong >= 2 && hasPeople && (hasRuntime || narrativeFilm || filmGenre)) {
  content_class = "movie";
  class_reason = "movie_candidate:two_independent_content_signals+people+runtime_or_narrative_or_genre";
} else if (strong == 0 && txt(detail_block_state) == "missing") {
  class_reason = "deferred:detail_block_missing";
} else if (strong == 0 && metadata > 0) {
  class_reason = "deferred:product_metadata_only";
} else if (strong == 0) {
  class_reason = "deferred:content_fields_not_extracted";
} else if (strong < 2) {
  class_reason = "single_content_signal_requires_corroboration";
} else {
  class_reason = "insufficient_independent_content_evidence";
}
if (content_class != "uncertain" && content_class != "not_applicable") {
  quality_state = content_class == "movie" ? "movie_candidate" : "source_classified";
}
