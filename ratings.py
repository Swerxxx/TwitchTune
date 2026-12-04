"""Equal-weight criterion ratings, with exact half-up rounding to 66."""
import json

CRITERIA = (('text', 'Текст'), ('beat', 'Бит'), ('flow', 'Флоу'),
            ('vibe', 'Вайб'), ('mix', 'Сведение / мастеринг'))


BEAT_CRITERIA = (('melody', 'Мелодия'), ('groove', 'Грув'), ('drums', 'Ударные'),
                 ('bass', 'Бас'), ('arrangement', 'Аранжировка'), ('mix', 'Сведение / мастеринг'))
COMBINED_CRITERIA = (('text', 'Текст'), ('flow', 'Флоу'), ('vibe', 'Вайб'),
                     ('melody', 'Мелодия'), ('groove', 'Грув'), ('drums', 'Ударные'),
                     ('bass', 'Бас'), ('arrangement', 'Аранжировка'), ('mix', 'Сведение / мастеринг'))

CRITERION_MAX = 6
REVIEW_MAXIMUMS = {1: CRITERION_MAX, 2: 10, 3: CRITERION_MAX, 4: CRITERION_MAX}


def review_criteria(mode):
    if mode == 'track':
        return CRITERIA
    if mode == 'beat':
        return BEAT_CRITERIA
    if mode == 'combined':
        return COMBINED_CRITERIA
    raise ValueError('Неизвестный режим оценки.')


def calculate(scores, text_enabled=True, *, maximum=CRITERION_MAX, mode='track'):
    if type(maximum) is not int or maximum not in REVIEW_MAXIMUMS.values():
        raise ValueError('Неизвестная шкала оценки.')
    if type(text_enabled) is not bool:
        raise ValueError('Укажи, оценивается ли текст.')
    active = [key for key, _ in review_criteria(mode) if key != 'text' or text_enabled]
    if any(type(scores.get(key)) is not int or not 1 <= scores[key] <= maximum for key in active):
        raise ValueError(f'Выбери оценку от 1 до {maximum} для каждого включённого критерия.')
    denominator = len(active) * (maximum - 1)
    points_above_minimum = sum(scores[key] - 1 for key in active)
    return 11 + (55 * points_above_minimum + denominator // 2) // denominator


def details(row):
    try:
        value = json.loads(row.get('rating_details') or '{}')
        maximum = REVIEW_MAXIMUMS[value['version']]
        mode = {3: 'beat', 4: 'combined'}.get(value['version'], 'track')
        calculate(value['scores'], value['text_enabled'], maximum=maximum, mode=mode)
        return value
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def slider_scores(review):
    if not review:
        return {}
    stored = review['scores']
    maximum = REVIEW_MAXIMUMS[review['version']]
    # Match the endpoints, with the original detail and total still stored.
    scores = {}
    steps = maximum - 1
    for key, _ in review_criteria(review_mode(review)):
        score = stored.get(key)
        if type(score) is int and 1 <= score <= maximum:
            scores[key] = 1 + ((score - 1) * (CRITERION_MAX - 1) + steps // 2) // steps
    return scores


def review_mode(review):
    return {3: 'beat', 4: 'combined'}.get(review['version'], 'track') if review else 'track'


def scores_for_save(row, scores, text_enabled, mode='track'):
    saved = details(row) if row else None
    if mode == 'track' and saved and saved['version'] == 2 and text_enabled == saved['text_enabled']:
        displayed = slider_scores(saved)
        if all(scores.get(key) == displayed.get(key) for key, _ in CRITERIA):
            return saved['scores'], REVIEW_MAXIMUMS[2]
    return scores, CRITERION_MAX


def score_label(row):
    return f"{row['rating']}/{row.get('rating_scale') or 10}" if row.get('rating') is not None else 'без оценки'


def rating_out_of_66(row):
    rating = row['rating']
    if row.get('rating_scale') == 66:
        return rating
    # Match the conversion used for older ratings in viewer profiles.
    return 11 + (rating - 1) * 55 / 9


def summary(row):
    value = details(row)
    if not value:
        return ''
    maximum = REVIEW_MAXIMUMS[value['version']]
    return ' · '.join(f"{label}: {value['scores'][key]}/{maximum}" if key != 'text' or value['text_enabled']
                      else 'Текст: не оценивается' for key, label in review_criteria(review_mode(value)))
