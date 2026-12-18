/**
 * Раскладка монтажного листа в кадры (спека 2026-08-31 §4).
 *
 * Python отдаёт намерение — какие файлы, в каком порядке, с каким смещением
 * внутри отрезка. Здесь оно превращается в абсолютные кадры по фактам о медиа,
 * которые читает `parseMedia`. Сама функция чистая: `media` приходит словарём,
 * поэтому тесты не трогают ни одного файла.
 */

export type MediaFacts = {
	durationInSeconds: number;
	videoDurationInSeconds?: number;
	audioDurationInSeconds?: number;
	fps: number;
	width: number;
	height: number;
	hasAudio?: boolean;
};

export const visualDuration = (facts: MediaFacts | undefined) =>
	facts?.videoDurationInSeconds ?? facts?.durationInSeconds ?? 0;

export const soundDuration = (facts: MediaFacts | undefined) =>
	facts?.audioDurationInSeconds ?? facts?.durationInSeconds ?? 0;

import type {Interval} from './ducking';
import type {EnvelopePoint} from './envelope';
import {placeStills, stillsDuration} from './stills';
import type {ListStill, PlacedStill, StillsSettings} from './stills';

const PROJECT_TRACKS = ['voice', 'sfx', 'music', 'ambience', 'foley'] as const;
type ProjectTrack = typeof PROJECT_TRACKS[number];
type ReplacementTrack = Exclude<ProjectTrack, 'voice'>;

type ListCaption = {text: string; offset: number; duration: number};

export type SegmentSound =
	| {mode: 'project'}
	| {mode: 'original'; volume: number; captions?: ListCaption[]}
	| {mode: 'background'; volume: number; replace?: ReplacementTrack[]};

export type ListSegment = {n: number; file: string; sound?: SegmentSound};

export type ListAudio = {
	id: string;
	file: string;
	segment: number;
	offset: number;
	volume: number;
	text?: string;
	/** Реплика для синхронизации, исключённая автором из микса. */
	mix?: boolean;
	/** Правило перехода реплики через стык. Старые листы дают предупреждение. */
	timing?: 'within' | 'cross-cut';
	/** Движение уровня внутри единицы: приближение, отдаление, затухание. */
	envelope?: EnvelopePoint[];
};

export type EditList = {
	schemaVersion?: 2;
	episode: string;
	format: '16x9' | '9x16';
	/** Режим сборки. Старые листы без поля читаются как 'video'. */
	mode?: 'video' | 'stills';
	segments: ListSegment[];
	stills?: ListStill[];
	stillsSettings?: StillsSettings;
	voice: ListAudio[];
	sfx: ListAudio[];
	music: ListAudio[];
	/**
	 * Подложка: непрерывный фон (море, ветер). Отдельно от sfx, потому что у
	 * неё другая громкость и потому что она, как музыка, обязана уступать речи.
	 */
	ambience?: ListAudio[];
	/**
	 * Фоли — дорожка фактуры на отрезок, сгенерированная по самому отрезку.
	 * Отдельный список, а не часть sfx: фоли непрерывен и потому НЕ должен
	 * приглушать музыку (иначе подложка исчезнет на всю серию), а sfx —
	 * событийный и должен.
	 */
	foley?: ListAudio[];
	duck: {gain: number; attackMs: number; releaseMs: number};
	/**
	 * Показывать ли субтитры. Решает КАРТОЧКА ЖАНРА на стороне Python
	 * (`montage.captions_on`), монтаж только слушается: до 2026-09-08 решение
	 * было зашито здесь — 9:16 всегда с субтитрами, 16:9 без них, — и поле
	 * `captions: always` познавательного жанра не работало. Старые листы без
	 * поля читаются как прежде: субтитры только в шортсе.
	 */
	captions?: boolean;
	expected: {segments: number; segmentSeconds: number; tolerance: number};
	shorts: {banner: string; background: string; accent: string};
};

export type PlacedSegment = {
	n: number;
	file: string;
	from: number;
	durationInFrames: number;
};

export type PlacedCaption = {
	id: string;
	from: number;
	durationInFrames: number;
	text?: string;
	sourceStart?: number;
	sourceDuration?: number;
};

export type PlacedAudio = PlacedCaption & {
	file: string;
	volume: number;
	envelope?: EnvelopePoint[];
};

export type Layout = {
	/** Режим: отрезки или кадры под озвучку. */
	mode: 'video' | 'stills';
	/** Кадры, разложенные по времени. Пусто в режиме отрезков. */
	stills: PlacedStill[];
	stillsSettings: StillsSettings;
	fps: number;
	width: number;
	height: number;
	durationInFrames: number;
	segments: PlacedSegment[];
	voice: PlacedAudio[];
	sfx: PlacedAudio[];
	music: PlacedAudio[];
	ambience: PlacedAudio[];
	foley: PlacedAudio[];
	original: PlacedAudio[];
	background: PlacedAudio[];
	captions: PlacedCaption[];
	warnings: string[];
	errors: string[];
};

const DEFAULT_FPS = 24;

// Окна заглушения идут по порядку отрезков. У правой части сохраняем позицию
// в файле, чтобы после склейки продолжились музыка, огибающая и текст.
const audibleParts = (entry: PlacedAudio, muted: Interval[]): PlacedAudio[] => {
	const to = entry.from + entry.durationInFrames;
	const cuts = muted.filter((cut) => cut.from < to && cut.to > entry.from);
	if (cuts.length === 0) return [entry];

	const part = (from: number, end: number): PlacedAudio => ({
		...entry,
		from,
		durationInFrames: end - from,
		sourceStart: from - entry.from,
		sourceDuration: entry.durationInFrames,
	});
	const parts: PlacedAudio[] = [];
	let from = entry.from;
	for (const cut of cuts) {
		if (from < cut.from) parts.push(part(from, cut.from));
		from = cut.to;
	}
	if (from < to) parts.push(part(from, to));
	return parts;
};

export const layout = (
	list: EditList,
	media: Record<string, MediaFacts>,
): Layout => {
	const warnings: string[] = [];
	const errors: string[] = [];
	const stillsMode = list.mode === 'stills';
	const stillsSettings: StillsSettings = list.stillsSettings ?? {
		minSeconds: 3,
		tailSeconds: 0.6,
		crossfadeSeconds: 0.4,
		zoom: 1.08,
	};

	// В режиме кадров опорного видео нет вовсе: fps задаём сами, а размер берём
	// у первого кадра — картинки тоже имеют ширину и высоту.
	const firstStill = stillsMode && list.stills?.length
		? media[list.stills[0].file]
		: undefined;
	const first = stillsMode
		? firstStill
		: list.segments.length
			? media[list.segments[0].file]
			: undefined;
	const fps = stillsMode ? DEFAULT_FPS : (first?.fps ?? DEFAULT_FPS);
	const width = first?.width ?? 0;
	const height = first?.height ?? 0;

	// Расхождение fps лечится ресемплом внутри OffthreadVideo и почти незаметно —
	// предупреждение. Расхождение размеров даёт видимое искажение — отказ
	// (решение 2026-08-01: разнобой внутри эпизода это ошибка конфигурации,
	// падение с внятным сообщением честнее молчаливого апскейла).
	for (const seg of list.segments) {
		const f = media[seg.file];
		const seconds = visualDuration(f);
		if (!f || seconds <= 0 || !Number.isFinite(seconds)) {
			errors.push(`нет измеренной длительности видео: ${seg.file}`);
			continue;
		}
		if (f.fps !== fps) {
			warnings.push(
				`${seg.file}: fps ${f.fps} против ${fps} у первого отрезка — ` +
					`кадры будут пересобраны ресемплом`,
			);
		}
		if (f.width !== width || f.height !== height) {
			errors.push(
				`${seg.file}: разрешение ${f.width}x${f.height} против ` +
					`${width}x${height} у первого отрезка`,
			);
		}
	}

	const toFrames = (seconds: number) => Math.round(seconds * fps);

	// Кадры накапливаются по отрезкам, а не округляются из суммы секунд: так
	// стыки не уплывают друг относительно друга на длинном эпизоде.
	const segments: PlacedSegment[] = [];
	const startFrameOf = new Map<number, number>();
	const durationFramesOf = new Map<number, number>();
	let cursor = 0;
	for (const seg of list.segments) {
		const durationInFrames = toFrames(visualDuration(media[seg.file]));
		segments.push({n: seg.n, file: seg.file, from: cursor, durationInFrames});
		startFrameOf.set(seg.n, cursor);
		durationFramesOf.set(seg.n, durationInFrames);
		cursor += durationInFrames;
	}
	// Раскладка кадров: длительность каждого диктует его реплика, измеренная
	// parseMedia. В режиме отрезков список пуст и на длительность не влияет.
	const stills: PlacedStill[] = stillsMode
		? placeStills(list.stills ?? [], list.voice, media, stillsSettings, fps)
		: [];

	// В режиме кадров единица привязки — КАДР, а не отрезок: карта стартов
	// заполняется из раскладки кадров. Без этого все реплики встали бы в начало
	// эпизода, потому что карта отрезков в этом режиме пуста.
	if (stillsMode) {
		for (const still of stills) {
			startFrameOf.set(still.n, still.from);
			durationFramesOf.set(still.n, still.durationInFrames);
		}
	}

	const durationInFrames = stillsMode ? stillsDuration(stills) : cursor;
	const muted: Record<ProjectTrack, Interval[]> = {
		voice: [], sfx: [], music: [], ambience: [], foley: [],
	};
	const original: PlacedAudio[] = [];
	const background: PlacedAudio[] = [];
	const originalCaptions: PlacedCaption[] = [];
	for (const [i, segment] of segments.entries()) {
		const sound = list.segments[i].sound;
		if (!sound || sound.mode === 'project') continue;
		if (media[segment.file]?.hasAudio === false) {
			errors.push(`${segment.file}: выбранный дубль без читаемого звукового потока`);
			continue;
		}
		const {from, durationInFrames: frames} = segment;
		const interval = {from, to: from + frames};
		const audioFrames = Math.min(frames, Math.max(1, toFrames(soundDuration(media[segment.file]))));
		const entry = {id: String(segment.n), file: segment.file,
			from, durationInFrames: audioFrames, volume: sound.volume};
		if (sound.mode === 'background') {
			background.push(entry);
			for (const track of sound.replace ?? []) muted[track].push(interval);
			continue;
		}

		original.push(entry);
		for (const track of PROJECT_TRACKS) muted[track].push(interval);
		for (const [index, caption] of (sound.captions ?? []).entries()) {
			const offset = toFrames(caption.offset);
			const end = toFrames(caption.offset + caption.duration);
			if (offset < 0 || end <= offset || end > frames) {
				errors.push(`${segment.file}: субтитр ${index + 1} выходит за границы оригинала`);
				continue;
			}
			originalCaptions.push({id: `original-${segment.n}-${index}`, text: caption.text,
				from: from + offset, durationInFrames: end - offset});
		}
	}

	const place = (entries: ListAudio[], track: ProjectTrack): PlacedAudio[] =>
		entries.flatMap((entry) => {
			const segmentStart = startFrameOf.get(entry.segment);
			if (segmentStart === undefined) {
				errors.push(`${entry.id}: ссылается на отрезок ${entry.segment}, ` +
					`которого нет в листе`);
				return [];
			}
			const duration = soundDuration(media[entry.file]);
			if (!duration || !Number.isFinite(duration) || duration < 0) {
				errors.push(`нет измеренной длительности звука: ${entry.file}`);
				return [];
			}
			const offset = toFrames(entry.offset);
			const from = segmentStart + offset;
			const frames = entry.timing ? toFrames(entry.offset + duration) - offset : toFrames(duration);
			const audioFrames = list.schemaVersion === 2 ? Math.max(1, frames) : frames;
			const segmentFrames = durationFramesOf.get(entry.segment) ?? 0;
			if (entry.timing === 'within' && !stillsMode) {
				const segment = segments.find((segment) => segment.n === entry.segment);
				const seconds = segment ? visualDuration(media[segment.file]) : 0;
				const overrun = entry.offset + duration - seconds;
				if (overrun > 1e-6) {
					errors.push(`${entry.id}: реплика выходит за границу отрезка ${entry.segment} ` +
						`на ${overrun.toFixed(3)} с. Измените смещение, текст или длительность отрезка`);
				}
			} else if (entry.timing === undefined && (track === 'voice' || track === 'sfx') &&
				offset + audioFrames > segmentFrames) {
				warnings.push(
					`${entry.id}: звук длиннее, чем остаток отрезка ` +
						`${entry.segment} — вылезает за его границу`,
				);
			}
			if (entry.timing === 'cross-cut' && from + audioFrames > durationInFrames) {
				errors.push(`${entry.id}: реплика выходит за конец эпизода`);
			}
			if (entry.mix === false || audioFrames === 0) return [];
			const placed: PlacedAudio = {
				id: entry.id,
				file: entry.file,
				volume: entry.volume,
				from,
				durationInFrames: audioFrames,
			};
			if (entry.text !== undefined) placed.text = entry.text;
			if (entry.envelope !== undefined) placed.envelope = entry.envelope;
			return audibleParts(placed, muted[track]);
		});
	const voice = place(list.voice, 'voice');

	const plannedSeconds = list.expected.segments * list.expected.segmentSeconds;
	const actualSeconds = durationInFrames / fps;
	if (
		plannedSeconds > 0 &&
		Math.abs(actualSeconds - plannedSeconds) >
			plannedSeconds * list.expected.tolerance
	) {
		warnings.push(
			`длительность ${actualSeconds.toFixed(2)}с вне допуска ±5% от ` +
				`плановой ${plannedSeconds}с — проверьте отрезки`,
		);
	}

	return {
		mode: stillsMode ? 'stills' : 'video',
		stills,
		stillsSettings,
		fps,
		width,
		height,
		durationInFrames,
		segments,
		voice,
		sfx: place(list.sfx, 'sfx'),
		music: place(list.music, 'music'),
		ambience: place(list.ambience ?? [], 'ambience'),
		foley: place(list.foley ?? [], 'foley'),
		original,
		background,
		captions: [...voice, ...originalCaptions],
		warnings,
		errors,
	};
};
