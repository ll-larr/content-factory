/**
 * `calculateMetadata` обеих композиций: читает факты о медиа и раскладывает
 * монтажный лист в кадры до старта рендера.
 *
 * Выполняется в бандле (и в Studio, и при рендере), поэтому `parseMedia` идёт с
 * ридером по умолчанию и `staticFile()`-ссылками — `nodeReader` тут неприменим.
 */
import {parseMedia} from '@remotion/media-parser';
import {staticFile} from 'remotion';
import {layout} from './metadata';
import {CANVAS_HEIGHT, CANVAS_WIDTH} from './shortsBox';
import type {EditList, Layout, MediaFacts} from './metadata';

export type EpisodeProps = EditList & {layout?: Layout};

// Холст шортса. Не выводится из исходника: 9:16 это сознательная смена формата,
// а не подгонка под то, что отдала модель.
export const SHORTS_WIDTH = CANVAS_WIDTH;
export const SHORTS_HEIGHT = CANVAS_HEIGHT;

// ВСЕ звуковые слои: без фактов о файле его длительность равна нулю, и Remotion
// отказывается рендерить кадр («durationInFrames must be positive»). Слой,
// забытый здесь, ломает рендер целиком — так вскрылись подложка и фоли
// (2026-09-05): фоли отсутствовал в списке с момента появления и молчал только
// потому, что живьём ни разу не запускался.
const audioFiles = (props: EditList) =>
	[
		...props.voice,
		...props.sfx,
		...props.music,
		...(props.ambience ?? []),
		...(props.foley ?? []),
	].map((a) => a.file);

const readFacts = async (
	file: string,
	isVideo: boolean,
	inspectAudio = false,
): Promise<MediaFacts> => {
	// У звуковых файлов нет ни fps, ни размеров — спрашивать их бессмысленно,
	// а у части контейнеров ещё и приводит к отказу парсера.
	const options = {
		src: staticFile(file),
		acknowledgeRemotionLicense: true,
	};
	const videoFields = {durationInSeconds: true, fps: true, dimensions: true} as const;
	if (/\.(mp4|m4a)$/i.test(file)) {
		const result = await parseMedia({...options,
			fields: {...videoFields, tracks: true, slowStructure: true}});
		const movie = result.slowStructure.type === 'iso-base-media'
			? result.slowStructure.boxes.find((box) => box.type === 'moov-box') : undefined;
		const timescale = movie?.children.find((box) => box.type === 'mvhd-box')?.timeScale;
		const tracks = movie?.children.filter((box) => box.type === 'trak-box') ?? [];
		const video = result.tracks.find((track) => track.type === 'video');
		const audio = result.tracks.find((track) => track.type === 'audio' && track.numberOfChannels > 0);
		const durationOf = (trackId: number | undefined) => {
			const header = tracks.map((box) => box.children.find((child) => child.type === 'tkhd-box'))
				.find((child) => child?.trackId === trackId);
			return header?.duration && timescale ? header.duration / timescale : undefined;
		};
		return {
			durationInSeconds: result.durationInSeconds ?? 0,
			videoDurationInSeconds: durationOf(video?.trackId),
			audioDurationInSeconds: durationOf(audio?.trackId),
			fps: result.fps ?? 0,
			width: result.dimensions?.width ?? 0,
			height: result.dimensions?.height ?? 0,
			hasAudio: Boolean(audio),
		};
	}
	const videoWithAudioFacts = inspectAudio
		? await parseMedia({...options, fields: {...videoFields, tracks: true}})
		: undefined;
	const result = videoWithAudioFacts ?? await parseMedia({...options,
		fields: isVideo ? videoFields : {durationInSeconds: true}});
	const dimensions = 'dimensions' in result ? result.dimensions : null;
	return {
		durationInSeconds: result.durationInSeconds ?? 0,
		fps: ('fps' in result ? result.fps : null) ?? 0,
		width: dimensions?.width ?? 0,
		height: dimensions?.height ?? 0,
		hasAudio: videoWithAudioFacts?.tracks.some((track) =>
			track.type === 'audio' && track.numberOfChannels > 0),
	};
};

const readStillFacts = (file: string): Promise<MediaFacts> => new Promise((resolve, reject) => {
	const image = new Image();
	image.onload = () => resolve({width: image.naturalWidth, height: image.naturalHeight,
		durationInSeconds: 0, fps: 0});
	image.onerror = () => reject(new Error(`${file}: кадр не открылся`));
	image.src = staticFile(file);
});

export const calculateEpisodeMetadata = async ({
	props,
}: {
	props: EpisodeProps;
}) => {
	const media: Record<string, MediaFacts> = {};
	const firstStill = props.schemaVersion === 2 ? props.stills?.[0] : undefined;
	const videoFiles = new Map<string, boolean>();
	for (const segment of props.segments) {
		videoFiles.set(segment.file, Boolean(videoFiles.get(segment.file) ||
			segment.sound?.mode === 'original' || segment.sound?.mode === 'background'));
	}
	await Promise.all([
		...[...videoFiles].map(async ([file, inspectAudio]) => {
			media[file] = await readFacts(file, true, inspectAudio);
		}),
		...[...new Set(audioFiles(props))].filter((file) => !videoFiles.has(file)).map(async (file) => {
			media[file] = await readFacts(file, false);
		}),
		firstStill && readStillFacts(firstStill.file).then((facts) => {
			media[firstStill.file] = facts;
		}),
	]);

	const placed = layout(props, media);

	// Отказ — исключение: рендер, который всё равно даст испорченный эпизод,
	// честнее не начинать. Предупреждения печатаются и не мешают.
	if (placed.errors.length > 0) {
		throw new Error(
			'МОНТАЖ НЕВОЗМОЖЕН:\n' +
				placed.errors.map((e) => `  - ${e}`).join('\n'),
		);
	}
	for (const warning of placed.warnings) {
		console.warn(`ВНИМАНИЕ: ${warning}`);
	}

	const shorts = props.format === '9x16';
	const nativeWidth = placed.width || SHORTS_HEIGHT;
	const wideWidth = props.schemaVersion === 2
		? Math.max(32, Math.round(nativeWidth / 32) * 32) : nativeWidth;
	return {
		// Композиция нулевой длины Remotion не примет; пустой лист бывает только
		// в Studio с дефолтными пропсами.
		durationInFrames: Math.max(1, placed.durationInFrames),
		fps: placed.fps,
		width: shorts ? SHORTS_WIDTH : wideWidth,
		height: shorts ? SHORTS_HEIGHT : props.schemaVersion === 2
			? (wideWidth * 9) / 16 : placed.height || SHORTS_WIDTH,
		props: {...props, layout: placed},
	};
};
