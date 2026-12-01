import { SurfaceCard, type SurfaceCardProps } from "../SurfaceCard";

export type CardProps = SurfaceCardProps;

export function Card(props: CardProps) {
  return <SurfaceCard {...props} />;
}
