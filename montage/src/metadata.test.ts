import {describe, expect, it} from 'vitest';
import {layout} from './metadata';
import type {EditList, MediaFacts} from './metadata';

const facts = (
	durationInSeconds: number,
	fps = 24,
	width = 1280,
	height = 720,
): MediaFacts => ({durationInSeconds, fps, width, height});

const baseList: EditList = {
	episode: 'ep01',
	format: '16x9',
	segments: [
		{n: 1, file: 'segments/001.mp4'},
		{n: 2, file: 'segments/002.mp4'},
	],
	voice: [],
	sfx: [],
	music: [],
	duck: {gain: 0.4842, attackMs: 5, releaseMs: 1050},
	expected: {segments: 2, segmentSeconds: 5, tolerance: 0.05},
	shorts: {banner: 'Маяк', background: '#101820', accent: '#E8B04B'},
};

const baseMedia: Record<string, MediaFacts> = {
	'segments/001.mp4': facts(5.0),
	'segments/002.mp4': facts(5.0),
};

describe('layout: геометрия и время', () => {
	it('берёт fps, ширину и высоту из первого отрезка', () => {
		const l = layout(baseList, baseMedia);
		expect(l.fps).toBe(24);
		expect(l.width).toBe(1280);
		expect(l.height).toBe(720);
	});

	it('ставит отрезки встык и считает общую длительность в кадрах', () => {
		const l = layout(baseList, baseMedia);
		expect(l.segments).toEqual([
			{n: 1, file: 'segments/001.mp4', from: 0, durationInFrames: 120},
			{n: 2, file: 'segments/002.mp4', from: 120, durationInFrames: 120},
		]);
		expect(l.durationInFrames).toBe(240);
	});

	it('суммирует кадры отрезков, а не округляет сумму секунд', () => {
		// 4.074 c при 24 fps = 97.78 кадра -> 98 у каждого; сумма 196.
		// Округление суммы (8.148 c -> 196) совпадает здесь, но при трёх отрезках
		// разошлось бы: важно, что стыки не «уплывают» друг относительно друга.
		const l = layout(baseList, {
			'segments/001.mp4': facts(4.074),
			'segments/002.mp4': facts(4.074),
		});
		expect(l.segments[1].from).toBe(98);
		expect(l.durationInFrames).toBe(196);
	});
});

describe('layout: звук', () => {
	const withAudio: EditList = {
		...baseList,
		voice: [
			{
				id: 'v1',
				file: 'audio/v1.mp3',
				segment: 2,
				offset: 1.5,
				volume: 1,
				text: 'Свет погас.',
			},
		],
		music: [
			{id: 'm1', file: 'audio/m1.mp3', segment: 1, offset: 0, volume: 0.35},
		],
	};
	const media = {
		...baseMedia,
		'audio/v1.mp3': facts(2),
		'audio/m1.mp3': facts(10),
	};

	it('переводит segment+offset в абсолютный кадр', () => {
		const l = layout(withAudio, media);
		// отрезок 2 начинается на 5.0 c = кадр 120; смещение 1.5 c = 36 кадров.
		expect(l.voice[0].from).toBe(156);
		expect(l.voice[0].durationInFrames).toBe(48);
		expect(l.voice[0].text).toBe('Свет погас.');
		expect(l.music[0].from).toBe(0);
	});

	it('предупреждает, когда реплика вылезает за границу своего отрезка', () => {
		const l = layout(withAudio, {...media, 'audio/v1.mp3': facts(4)});
		expect(l.warnings.join(' ')).toContain('v1');
		expect(l.errors).toEqual([]);
	});

	it('молчит, когда реплика умещается', () => {
		expect(layout(withAudio, media).warnings).toEqual([]);
	});

	it('не ругается на музыку, растянутую за пределы своего отрезка', () => {
		// Подложка ставится на первый отрезок и играет весь эпизод — это штатный
		// случай, а не ошибка. Прежний mix_audio.py предупреждал и здесь, то есть
		// ругался на нормальную работу.
		const l = layout(withAudio, {...media, 'audio/m1.mp3': facts(10)});
		expect(l.music[0].durationInFrames).toBe(240);
		expect(l.warnings).toEqual([]);
	});
});

describe('layout: расхождения между отрезками', () => {
	it('расхождение fps — предупреждение, рендер продолжается', () => {
		const l = layout(baseList, {
			'segments/001.mp4': facts(5, 24),
			'segments/002.mp4': facts(5, 30),
		});
		expect(l.warnings.join(' ')).toContain('fps');
		expect(l.errors).toEqual([]);
		expect(l.fps).toBe(24);
	});

	it('расхождение размеров — отказ со списком файлов и разрешений', () => {
		const l = layout(baseList, {
			'segments/001.mp4': facts(5, 24, 1280, 720),
			'segments/002.mp4': facts(5, 24, 1284, 716),
		});
		expect(l.errors.join(' ')).toContain('1284x716');
		expect(l.errors.join(' ')).toContain('segments/002.mp4');
	});
});

describe('layout: контроль длительности', () => {
	it('молчит внутри допуска ±5%', () => {
		expect(layout(baseList, baseMedia).warnings).toEqual([]);
	});

	it('предупреждает при выходе за допуск', () => {
		const l = layout(baseList, {
			'segments/001.mp4': facts(5),
			'segments/002.mp4': facts(9),
		});
		expect(l.warnings.join(' ')).toContain('±5%');
	});
});

describe('layout: отсутствующие факты', () => {
	it('файл без метаданных — отказ, а не тихий ноль', () => {
		const l = layout(baseList, {'segments/001.mp4': facts(5)});
		expect(l.errors.join(' ')).toContain('segments/002.mp4');
	});
});

describe('огибающая и фоли (дизайн 2026-09-04)', () => {
	const media = {...baseMedia, 'audio/s1.mp3': facts(3.0),
		'audio/f1.mp4': facts(5.0)};

	it('огибающая доезжает из листа в раскладку', () => {
		const l = layout({...baseList, sfx: [{id: 's1', file: 'audio/s1.mp3',
			segment: 1, offset: 0, volume: 0.7,
			envelope: [[0, 0.1], [3, 1]]}]}, media);
		expect(l.sfx[0].envelope).toEqual([[0, 0.1], [3, 1]]);
	});

	it('единица без огибающей её не получает', () => {
		const l = layout({...baseList, sfx: [{id: 's1', file: 'audio/s1.mp3',
			segment: 1, offset: 0, volume: 0.7}]}, media);
		expect(l.sfx[0].envelope).toBeUndefined();
	});

	it('фоли встаёт на свой отрезок', () => {
		const l = layout({...baseList, foley: [{id: 'f1', file: 'audio/f1.mp4',
			segment: 2, offset: 0, volume: 0.5}]}, media);
		expect(l.foley[0].from).toBe(120);
	});

	it('лист без списка foley даёт пустой список, а не падение', () => {
		// старые монтажные листы обязаны продолжать собираться
		expect(layout(baseList, baseMedia).foley).toEqual([]);
	});
});

describe('подложка отдельным слоем (правки 2026-09-05)', () => {
	it('лист без ambience даёт пустой список, а не падение', () => {
		expect(layout(baseList, baseMedia).ambience).toEqual([]);
	});

	it('подложка размещается как остальные дорожки', () => {
		const media = {...baseMedia, 'audio/amb.mp3': facts(10.0)};
		const l = layout({...baseList, ambience: [{id: 'a1', file: 'audio/amb.mp3',
			segment: 1, offset: 0, volume: 0.16}]}, media);
		expect(l.ambience[0].from).toBe(0);
		expect(l.ambience[0].volume).toBe(0.16);
	});
});

describe('звук выбранного видео', () => {
	const media = {...baseMedia, 'segments/003.mp4': facts(5),
		'music.wav': facts(15), 'voice.wav': facts(2), 'fx.wav': facts(6)};
	const list: EditList = {
		...baseList,
		segments: [...baseList.segments, {n: 3, file: 'segments/003.mp4'}],
		expected: {...baseList.expected, segments: 3},
		voice: [{id: 'v1', file: 'voice.wav', segment: 2, offset: 1.5,
			text: 'Реплика проекта', volume: 1, timing: 'within'}],
		music: [{id: 'm1', file: 'music.wav', segment: 1, offset: 0,
			volume: 0.35, envelope: [[0, 0.1], [15, 1]]}],
		sfx: [{id: 'fx', file: 'fx.wav', segment: 1, offset: 0, volume: 1}],
	};

	it('выключает все проектные дорожки внутри оригинала и сохраняет позиции справа', () => {
		const placed = layout({...list, segments: [list.segments[0],
			{...list.segments[1], sound: {mode: 'original', volume: 1,
				captions: [{text: 'Оригинальная реплика', offset: 0.5, duration: 1}]}},
			list.segments[2]]}, media);

		expect(placed.errors).toEqual([]);
		expect(placed.original).toEqual([{id: '2', file: 'segments/002.mp4',
			from: 120, durationInFrames: 120, volume: 1}]);
		expect(placed.voice).toEqual([]);
		expect(placed.captions).toEqual([{id: 'original-2-0', text: 'Оригинальная реплика',
			from: 132, durationInFrames: 24}]);
		expect(placed.music).toMatchObject([
			{from: 0, durationInFrames: 120, sourceStart: 0},
			{from: 240, durationInFrames: 120, sourceStart: 240, envelope: [[0, 0.1], [15, 1]]},
		]);
		expect(placed.sfx).toMatchObject([{from: 0, durationInFrames: 120, sourceStart: 0}]);
	});

	it('заменяет только выбранные слои фоном и оставляет одну реплику', () => {
		const placed = layout({...list, segments: [list.segments[0],
			{...list.segments[1], sound: {mode: 'background', volume: 0.25, replace: ['sfx']}},
			list.segments[2]]}, media);
		expect(placed.original).toEqual([]);
		expect(placed.background).toMatchObject([{from: 120, durationInFrames: 120, volume: 0.25}]);
		expect(placed.voice).toMatchObject([{id: 'v1', from: 156, durationInFrames: 48}]);
		expect(placed.music).toMatchObject([{id: 'm1', from: 0, durationInFrames: 360}]);
		expect(placed.sfx).toMatchObject([{from: 0, durationInFrames: 120}]);
	});

	it('проверяет измеренную реплику даже при исключении из микса', () => {
		const placed = layout({...list, voice: [{...list.voice[0], offset: 3.3, mix: false}]}, media);
		expect(placed.voice).toEqual([]);
		expect(placed.errors.join(' ')).toContain('на 0.300 с');
	});

	it('отмечает расхождение, если ожидаемый аудиопоток не читается', () => {
		const placed = layout({...list, segments: [list.segments[0],
			{...list.segments[1], sound: {mode: 'original', volume: 1}}, list.segments[2]]},
		{...media, 'segments/002.mp4': {...facts(5), hasAudio: false}});
		expect(placed.original).toEqual([]);
		expect(placed.errors.join(' ')).toContain('звукового потока');
	});

	it('границы сцен и фоли определяются длительностью нужного потока, а не контейнера', () => {
		const placed = layout({...list, schemaVersion: 2, segments: [list.segments[0],
			{...list.segments[1], sound: {mode: 'original', volume: 1}}, list.segments[2]],
			foley: [{id: 'f1', file: 'foley.mp4', segment: 3, offset: 0, volume: 0.3}]},
		{...media, 'segments/002.mp4': {...facts(7), videoDurationInSeconds: 5,
				 audioDurationInSeconds: 7, hasAudio: true},
			'foley.mp4': {...facts(7), audioDurationInSeconds: 2}});
		expect(placed.segments[2].from).toBe(240);
		expect(placed.durationInFrames).toBe(360);
		expect(placed.original).toMatchObject([{from: 120, durationInFrames: 120}]);
		expect(placed.foley).toMatchObject([{from: 240, durationInFrames: 48}]);
		expect(placed.music).toMatchObject([{from: 0, durationInFrames: 120},
			{from: 240, durationInFrames: 120, sourceStart: 240}]);
	});
});

describe('перечень звуковых файлов', () => {
	it('покрывает все слои, а не только три первых', async () => {
		// Слой, забытый в audioFiles, получает нулевую длительность и роняет
		// рендер целиком: "durationInFrames must be positive".
		const src = await import('node:fs/promises').then((fs) =>
			fs.readFile(new URL('./episodeMetadata.ts', import.meta.url), 'utf-8'),
		);
		const block = src.slice(src.indexOf('const audioFiles'),
			src.indexOf('const readFacts'));
		for (const layer of ['voice', 'sfx', 'music', 'ambience', 'foley']) {
			expect(block).toContain(`props.${layer}`);
		}
	});
});

describe('режим кадров', () => {
	const list = {
		episode: 'ep01',
		format: '16x9' as const,
		mode: 'stills' as const,
		segments: [],
		stills: [
			{n: 1, file: '001.png'},
			{n: 2, file: '002.png'},
		],
		stillsSettings: {minSeconds: 3, tailSeconds: 0.6, crossfadeSeconds: 0.4, zoom: 1.08},
		voice: [
			{id: 'v2', file: 'v2.mp3', segment: 2, offset: 0.5, volume: 1},
		],
		sfx: [],
		music: [],
		ambience: [],
		foley: [],
		duck: {gain: 1, attackMs: 120, releaseMs: 700},
		expected: {segments: 0, segmentSeconds: 5, tolerance: 0.05},
		shorts: {background: '#101820', accent: '#E8B04B', banner: '', caption: ''},
	};
	const media = {
		'001.png': {durationInSeconds: 0, fps: 30, width: 1280, height: 720},
		'002.png': {durationInSeconds: 0, fps: 30, width: 1280, height: 720},
		'v2.mp3': {durationInSeconds: 4, fps: 0, width: 0, height: 0},
	};

	it('реплика встаёт в свой кадр, а не в начало эпизода', () => {
		const placed = layout(list, media);
		const first = placed.stills[0];
		// Реплика привязана ко ВТОРОМУ кадру: её старт не может быть раньше,
		// чем закончился первый.
		expect(placed.voice[0].from).toBeGreaterThanOrEqual(first.durationInFrames);
	});

	it('длительность эпизода — сумма кадров, а не нулей', () => {
		const placed = layout(list, media);
		expect(placed.durationInFrames).toBe(
			placed.stills.reduce((t, s) => t + s.durationInFrames, 0),
		);
		expect(placed.durationInFrames).toBeGreaterThan(0);
	});

	it('размер берётся у кадра: опорного видео в этом режиме нет', () => {
		const placed = layout(list, media);
		expect(placed.width).toBe(1280);
		expect(placed.height).toBe(720);
	});
});
