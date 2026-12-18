/**
 * Звуковые слои эпизода: речь, SFX и музыка с приглушением под ними.
 *
 * Громкости перенесены из mix_audio.py вместе с их обоснованием и лежат в
 * монтажном листе (`volume` каждой единицы): речь 1.0, SFX 0.7, музыка 0.35.
 * Музыка, подложка и оригинальный фон уступают речи проекта.
 */
import React, {useMemo} from 'react';
import {Audio, Sequence, staticFile, useVideoConfig} from 'remotion';
import {duckingOptions, musicVolumeAtFrame} from './ducking';
import type {Interval} from './ducking';
import {envelopeVolumeAtFrame, staticTrackVolume} from './envelope';
import type {Layout, PlacedAudio} from './metadata';

type Duck = {gain: number; attackMs: number; releaseMs: number};

const AudioPart: React.FC<{
	entry: PlacedAudio;
	volume: number | ((frame: number) => number);
}> = ({entry, volume}) => (
	<Sequence from={entry.from} durationInFrames={entry.durationInFrames} layout="none">
		<Audio src={staticFile(entry.file)} trimBefore={entry.sourceStart || undefined}
			volume={volume} />
	</Sequence>
);

const StaticTrack: React.FC<{entry: PlacedAudio}> = ({entry}) => {
	const {fps} = useVideoConfig();
	const volume = staticTrackVolume(entry.volume, entry.envelope, fps);
	return <AudioPart entry={entry} volume={typeof volume === 'number' ? volume
		: (frame) => volume(frame + (entry.sourceStart ?? 0))} />;
};

/** Дорожка, уступающая речи: музыка и подложка ведут себя одинаково. */
const DuckedTrack: React.FC<{
	entry: PlacedAudio;
	intervals: Interval[];
	duck: Duck;
}> = ({entry, intervals, duck}) => {
	const {fps} = useVideoConfig();
	const opts = useMemo(
		() => duckingOptions(duck, entry.volume, fps),
		[duck, entry.volume, fps],
	);
	return (
		<AudioPart entry={entry} volume={(frame) => {
			const ducked = musicVolumeAtFrame(frame + entry.from, intervals, opts);
			return entry.envelope ? envelopeVolumeAtFrame(
				frame + (entry.sourceStart ?? 0), entry.envelope, ducked, fps,
			) : ducked;
		}} />
	);
};

export const AudioBed: React.FC<{
	layout: Layout;
	duck: Duck;
}> = ({layout, duck}) => {
	// Приглушение вызывает ТОЛЬКО речь. Пока в этот список входили и эффекты,
	// шестидесятисекундная подложка моря держала музыку приглушённой весь
	// эпизод, а сама не уступала ничему — речи под ней было не слышно (живой
	// прогон 2026-09-05). Освобождать место надо под слова, а не под шум.
	const intervals: Interval[] = useMemo(
		() =>
			layout.voice.map((entry) => ({
				from: entry.from,
				to: entry.from + entry.durationInFrames,
			})),
		[layout.voice],
	);

	return (
		<>
			{layout.voice.map((entry) => (
				<StaticTrack key={`v-${entry.id}-${entry.from}`} entry={entry} />
			))}
			{layout.sfx.map((entry) => (
				<StaticTrack key={`s-${entry.id}-${entry.from}`} entry={entry} />
			))}
			{layout.foley.map((entry) => (
				<StaticTrack key={`f-${entry.id}-${entry.from}`} entry={entry} />
			))}
			{layout.original.map((entry) => (
				<StaticTrack key={`o-${entry.id}`} entry={entry} />
			))}
			{layout.background.map((entry) => (
				<DuckedTrack key={`b-${entry.id}`} entry={entry}
					intervals={intervals} duck={duck} />
			))}
			{layout.music.map((entry) => (
				<DuckedTrack
					key={`m-${entry.id}-${entry.from}`}
					entry={entry}
					intervals={intervals}
					duck={duck}
				/>
			))}
			{layout.ambience.map((entry) => (
				<DuckedTrack
					key={`a-${entry.id}-${entry.from}`}
					entry={entry}
					intervals={intervals}
					duck={duck}
				/>
			))}
		</>
	);
};
